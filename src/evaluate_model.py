"""
Model evaluation script for AeroPredict.

Evaluates the trained LSTM model on test data and generates:
- RUL prediction metrics (MAE, RMSE, MAPE) over every sliding window
- The standard C-MAPSS benchmark: one prediction per engine at its last
  observed cycle, scored with RMSE and the NASA scoring function. Published
  FD001 results use this protocol, so compare against these numbers, not the
  all-window ones.
- Prediction vs actual scatter plot
- Training/validation loss curves
- Residual analysis
"""
import os
import sys

import matplotlib
import mlflow
import mlflow.pytorch
import numpy as np
import torch

matplotlib.use("Agg")

import joblib
import matplotlib.pyplot as plt
import pandas as pd
from sklearn.metrics import mean_absolute_error, mean_squared_error

sys.path.append(os.path.dirname(os.path.abspath(__file__)))
from data_preprocessing import (
    RAW_COLUMNS,
    SENSOR_COLUMNS,
    load_and_clean_data,
    preprocess_for_inference,
)


def nasa_score(predictions: np.ndarray, actuals: np.ndarray) -> float:
    """C-MAPSS scoring function: late predictions cost more than early ones."""
    d = np.asarray(predictions, dtype=float) - np.asarray(actuals, dtype=float)
    return float(np.sum(np.where(d < 0, np.exp(-d / 13.0) - 1, np.exp(d / 10.0) - 1)))


def last_cycle_benchmark(
    model,
    test_data_path: str,
    rul_file: str,
    scaler,
    device=None,
    window_size: int = 50,
    rul_cap: float = 125,
) -> dict:
    """Score one prediction per engine, made at its last observed cycle.

    This is the protocol published C-MAPSS results use. Each engine's input is
    built with ``preprocess_for_inference``, the same transform the API applies
    to an upload, so engines shorter than the window are padded exactly as in
    serving instead of being dropped. The sliding-window metrics in
    ``evaluate_model`` skip those engines and never score the final window.

    Returns RMSE/MAE against the true RUL capped at ``rul_cap`` (the convention
    for models trained on a capped target) and uncapped, plus the NASA score.
    """
    device = device or torch.device("cpu")
    df = pd.read_csv(test_data_path, sep=r"\s+", header=None, names=RAW_COLUMNS)
    truth = pd.read_csv(rul_file, sep=r"\s+", header=None).iloc[:, 0].to_numpy(dtype=float)

    predictions, padded = [], 0
    for _, engine in df.groupby("id", sort=True):
        engine = engine.sort_values("cycle")
        padded += len(engine) < window_size
        x = preprocess_for_inference(engine[SENSOR_COLUMNS], scaler, window_size).to(device)
        with torch.no_grad():
            predictions.append(float(model(x).cpu().numpy().ravel()[0]))
    predictions = np.array(predictions)
    if len(predictions) != len(truth):
        raise ValueError(
            f"{rul_file} has {len(truth)} RUL values for {len(predictions)} engines"
        )

    capped = np.minimum(truth, rul_cap)
    return {
        "n_engines": len(predictions),
        "n_padded": int(padded),
        "rmse": float(np.sqrt(np.mean((predictions - capped) ** 2))),
        "mae": float(np.mean(np.abs(predictions - capped))),
        "nasa_score": nasa_score(predictions, capped),
        "rmse_uncapped": float(np.sqrt(np.mean((predictions - truth) ** 2))),
    }


def evaluate_model(
    model_path: str = "models/lstm_best.pt",
    test_data_path: str = "/opt/airflow/data/test_FD001.txt",
    rul_file: str = "/opt/airflow/data/RUL_FD001.txt",
    output_dir: str = "plots",
):
    """Evaluate the LSTM model and generate diagnostic plots.

    Args:
        model_path: Path to the saved model
        test_data_path: Path to test data file
        rul_file: Path to the matching RUL_FDxxx.txt ground-truth file. Without
            it the test target is fabricated (see load_and_clean_data).
        output_dir: Directory to save plots
    """
    os.makedirs(output_dir, exist_ok=True)

    # 1. Load Model
    device = torch.device("cuda" if torch.cuda.is_available() else "cpu")

    try:
        model = mlflow.pytorch.load_model(model_path)
    except Exception:
        model = torch.jit.load(model_path, map_location=device)

    model = model.to(device)
    model.eval()

    # 2. Load Test Data. Reuse the training scaler so evaluation matches the
    # distribution the model was fitted on.
    scaler_path = os.path.join(os.path.dirname(model_path), "scaler.joblib")
    scaler = joblib.load(scaler_path) if os.path.exists(scaler_path) else None
    if scaler is None:
        print(f"WARNING: no scaler at {scaler_path}; fitting one on the test file. "
              "Metrics will not reflect serving behaviour.")
    X_test, y_test, _ = load_and_clean_data(test_data_path, rul_file=rul_file, scaler=scaler)
    X_test = X_test.to(device)
    y_test = y_test.to(device)

    # 3. Predict
    with torch.no_grad():
        predictions = model(X_test).cpu().numpy().flatten()
        actuals = y_test.cpu().numpy().flatten()

    # 4. Calculate Metrics
    mae = mean_absolute_error(actuals, predictions)
    rmse = np.sqrt(mean_squared_error(actuals, predictions))
    mape = np.mean(np.abs((actuals - predictions) / np.maximum(actuals, 1))) * 100

    print("Test Metrics (every sliding window):")
    print(f"  MAE:  {mae:.2f} cycles")
    print(f"  RMSE: {rmse:.2f} cycles")
    print(f"  MAPE: {mape:.2f}%")

    benchmark = None
    if scaler is not None:
        benchmark = last_cycle_benchmark(model, test_data_path, rul_file, scaler, device)
        print(f"C-MAPSS benchmark (last cycle of {benchmark['n_engines']} engines, "
              f"{benchmark['n_padded']} padded):")
        print(f"  RMSE: {benchmark['rmse']:.2f} cycles (true RUL capped at 125; "
              f"{benchmark['rmse_uncapped']:.2f} uncapped)")
        print(f"  MAE:  {benchmark['mae']:.2f} cycles")
        print(f"  NASA score: {benchmark['nasa_score']:.0f}")

    # 5. Log to MLflow
    mlflow.set_tracking_uri(os.getenv("MLFLOW_TRACKING_URI", "http://mlflow:5000"))
    with mlflow.start_run(run_name="evaluation"):
        mlflow.log_metrics({
            "test_mae": mae,
            "test_rmse": rmse,
            "test_mape": mape,
        })
        if benchmark is not None:
            mlflow.log_metrics({
                "benchmark_rmse": benchmark["rmse"],
                "benchmark_mae": benchmark["mae"],
                "benchmark_nasa_score": benchmark["nasa_score"],
                "benchmark_rmse_uncapped": benchmark["rmse_uncapped"],
            })

        # 6. Generate Plots
        # Prediction vs Actual
        fig, ax = plt.subplots(figsize=(10, 6))
        ax.scatter(actuals, predictions, alpha=0.3, s=10)
        ax.plot([0, max(actuals)], [0, max(actuals)], "r--", label="Perfect Prediction")
        ax.set_xlabel("Actual RUL (cycles)")
        ax.set_ylabel("Predicted RUL (cycles)")
        ax.set_title("RUL Prediction: Predicted vs Actual")
        ax.legend()
        plot_path = os.path.join(output_dir, "prediction_scatter.png")
        fig.savefig(plot_path, dpi=150, bbox_inches="tight")
        plt.close(fig)
        mlflow.log_artifact(plot_path)

        # Residuals
        residuals = predictions - actuals
        fig, ax = plt.subplots(figsize=(10, 6))
        ax.scatter(predictions, residuals, alpha=0.3, s=10)
        ax.axhline(y=0, color="r", linestyle="--")
        ax.set_xlabel("Predicted RUL (cycles)")
        ax.set_ylabel("Residuals (Pred - Actual)")
        ax.set_title("Residual Analysis")
        plot_path = os.path.join(output_dir, "residuals.png")
        fig.savefig(plot_path, dpi=150, bbox_inches="tight")
        plt.close(fig)
        mlflow.log_artifact(plot_path)

        # RUL Distribution
        fig, ax = plt.subplots(figsize=(10, 6))
        ax.hist(actuals, bins=50, alpha=0.7, label="Actual", density=True)
        ax.hist(predictions, bins=50, alpha=0.7, label="Predicted", density=True)
        ax.set_xlabel("RUL (cycles)")
        ax.set_ylabel("Density")
        ax.set_title("RUL Distribution: Actual vs Predicted")
        ax.legend()
        plot_path = os.path.join(output_dir, "rul_distribution.png")
        fig.savefig(plot_path, dpi=150, bbox_inches="tight")
        plt.close(fig)
        mlflow.log_artifact(plot_path)

    print(f"\nPlots saved to {output_dir}/")
    return {"mae": mae, "rmse": rmse, "mape": mape, "benchmark": benchmark}


if __name__ == "__main__":
    evaluate_model()
