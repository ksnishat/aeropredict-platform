# FILE: src/explain_model.py
"""Gradient attribution for the AeroPredict RUL LSTM (Captum).

Answers: *which of the 21 C-MAPSS sensors drive the remaining-useful-life
prediction?*

Method
------
Integrated Gradients (IG) is the primary attributor. IG is chosen over plain
saliency because it satisfies completeness and is far less noisy: it integrates
the gradient of the output along a straight path from a baseline (a zero window,
i.e. every sensor at its MinMax-scaled minimum) to the real input. The
attribution is computed in *scaled* space (the space the model actually sees),
then summed over the 50-cycle time axis to give one importance score per sensor.

We also run two secondary attributors as a sanity cross-check:
  - Saliency (vanilla gradient magnitude)
  - GradientShap (stochastic, baseline-sampled)

If the three methods broadly agree on the top sensors, the ranking is robust
rather than an artefact of one method's assumptions.

Usage
-----
    python src/explain_model.py                 # uses models/ + in-repo data
    python src/explain_model.py --n-windows 256 # more samples, slower
"""
import argparse
import os
import sys

import numpy as np
import torch

sys.path.append(os.path.dirname(os.path.abspath(__file__)))
from data_preprocessing import SENSOR_COLUMNS, load_and_clean_data
from train_model import AirglowLSTM, _default_data_path

# Canonical C-MAPSS sensor meanings, Saxena, Goebel, Simon & Eklund (2008),
# "Damage Propagation Modeling for Aircraft Engine Run-to-Failure Simulation",
# PHM08 Table 2. The mapping is positional: sensor k = k-th row of Table 2,
# which is the order the C-MAPSS files use for columns 6-26. Only the symbols
# and short descriptions are kept here; the paper is the source of truth.
SENSOR_NAMES = {
    "s1": "T2 — fan inlet total temp",
    "s2": "T24 — LPC outlet total temp",
    "s3": "T30 — HPC outlet total temp",
    "s4": "T50 — LPT outlet total temp",
    "s5": "P2 — fan inlet pressure",
    "s6": "P15 — bypass-duct total pressure",
    "s7": "P30 — HPC outlet total pressure",
    "s8": "Nf — physical fan speed",
    "s9": "Nc — physical core speed",
    "s10": "epr — engine pressure ratio (P50/P2)",
    "s11": "Ps30 — HPC outlet static pressure",
    "s12": "phi — fuel flow / Ps30",
    "s13": "NRf — corrected fan speed",
    "s14": "NRc — corrected core speed",
    "s15": "BPR — bypass ratio",
    "s16": "farB — burner fuel-air ratio",
    "s17": "htBleed — bleed enthalpy",
    "s18": "Nf_dmd — demanded fan speed",
    "s19": "PCNfR_dmd — demanded corrected fan speed",
    "s20": "W31 — HPT coolant bleed",
    "s21": "W32 — LPT coolant bleed",
}


def _load_model(model_dir: str, device: torch.device) -> AirglowLSTM:
    """Rebuild the eager AirglowLSTM and load the TorchScript weights.

    Captum needs a plain nn.Module with a differentiable forward, so the serving
    TorchScript archive is loaded and its state_dict copied into a fresh eager
    model of the same architecture.
    """
    scripted = torch.jit.load(os.path.join(model_dir, "lstm_best.pt"), map_location=device)
    # Infer architecture from the loaded weights.
    state = scripted.state_dict()
    input_size = state["lstm.weight_ih_l0"].shape[1]
    hidden_size = state["lstm.weight_hh_l0"].shape[1]
    # num_layers = number of distinct layer indices present in the weights.
    num_layers = len({k.split("_l")[-1] for k in state if "weight_ih" in k})
    model = AirglowLSTM(input_size=input_size, hidden_size=hidden_size, num_layers=num_layers)
    model.load_state_dict(state)
    return model.to(device).eval()


def _ig_attribution(model, inputs, baseline, device):
    from captum.attr import IntegratedGradients

    ig = IntegratedGradients(model)
    attributions = ig.attribute(
        inputs,
        baselines=baseline,
        n_steps=50,
        internal_batch_size=32,
        return_convergence_delta=True,
    )
    attr, delta = attributions
    return attr, delta


def main():
    parser = argparse.ArgumentParser(description="Explain the AeroPredict RUL LSTM with Captum.")
    parser.add_argument("--model-dir", default="models")
    parser.add_argument("--data-path", default=None)
    parser.add_argument("--n-windows", type=int, default=256, help="How many windows to average over.")
    parser.add_argument("--window-size", type=int, default=50)
    parser.add_argument("--rul-cap", type=int, default=125)
    parser.add_argument("--out", default="docs/attribution", help="Output directory for the report.")
    parser.add_argument(
        "--device",
        default="cuda" if torch.cuda.is_available() else "cpu",
        help="Torch device for attribution. Use 'cpu' on a small GPU: the native "
        "LSTM backward pass (cuDNN disabled) is memory-heavy and 512 windows can "
        "exceed 4 GB. Results are the same within float tolerance.",
    )
    args = parser.parse_args()

    device = torch.device(args.device)
    print(f"Device: {device}")

    # cuDNN's fused RNN cannot run a backward pass in eval mode, which every
    # gradient attributor needs. Disabling cuDNN routes the LSTM through the
    # native, fully differentiable implementation. This only affects this
    # process; serving is untouched.
    torch.backends.cudnn.enabled = False

    # 1. Model + data (reuse the training scaler so inputs are in-distribution).
    model = _load_model(args.model_dir, device)
    data_path = args.data_path or _default_data_path()
    X, _, scaler = load_and_clean_data(data_path, window_size=args.window_size, rul_cap=args.rul_cap)
    print(f"Loaded {len(X)} windows, shape {tuple(X.shape)}")

    # 2. Sample a representative, evenly-spaced subset across the run order.
    n = min(args.n_windows, len(X))
    idx = np.linspace(0, len(X) - 1, n).astype(int)
    inputs = X[idx].to(device)

    # Baseline: a zero window (every sensor at its scaled minimum).
    baseline = torch.zeros_like(inputs[:1]).to(device)

    # 3. Integrated Gradients (primary).
    attr, delta = _ig_attribution(model, inputs, baseline, device)
    # attr: (n, window, channels) -> sum over time -> per-sensor importance.
    sensor_ig = attr.abs().sum(dim=1).mean(dim=0).detach().cpu().numpy()
    print(f"IG convergence delta (mean |.|): {delta.abs().mean().item():.6f}")

    # 4. Cross-checks: Saliency and GradientShap.
    from captum.attr import GradientShap, Saliency

    sal = Saliency(model).attribute(inputs).abs().sum(dim=1).mean(dim=0).detach().cpu().numpy()

    gs_baseline = torch.zeros(4, *inputs.shape[1:]).to(device)
    gs = GradientShap(model).attribute(inputs, gs_baseline, n_samples=25, stdevs=0.05)
    gs = gs.abs().sum(dim=1).mean(dim=0).detach().cpu().numpy()

    # 5. Rank sensors by IG and normalise for readability.
    order = np.argsort(sensor_ig)[::-1]
    total = sensor_ig.sum()
    share = (sensor_ig / total * 100.0) if total > 0 else sensor_ig

    print("\n=== Sensor importance (Integrated Gradients, averaged over "
          f"{n} windows) ===")
    print(f"{'rank':>4}  {'sensor':<6}  {'IG%':>7}  {'Saliency':>10}  {'GradShap':>10}")
    for rank, i in enumerate(order, 1):
        print(f"{rank:>4}  {SENSOR_COLUMNS[i]:<6}  {share[i]:>6.2f}%  "
              f"{sal[i]:>10.4f}  {gs[i]:>10.4f}")

    # 6. Write a Markdown report + raw CSV.
    os.makedirs(args.out, exist_ok=True)
    md_path = os.path.join(args.out, "sensor_attribution.md")
    with open(md_path, "w") as fh:
        fh.write("# AeroPredict — Sensor Attribution (Captum Integrated Gradients)\n\n")
        fh.write(f"- Windows analysed: **{n}** (of {len(X)})\n")
        fh.write(f"- Input shape: `(window={args.window_size}, sensors={len(SENSOR_COLUMNS)})`\n")
        fh.write("- Baseline: zero window (all sensors at scaled minimum)\n")
        fh.write(f"- IG convergence delta (mean abs): `{delta.abs().mean().item():.6f}`\n\n")
        fh.write("## Top sensors driving RUL\n\n")
        fh.write("| Rank | Sensor | Meaning (Saxena 2008, Table 2) | IG share | Saliency | GradientShap |\n")
        fh.write("|-----:|--------|--------------------------------|---------:|---------:|-------------:|\n")
        for rank, i in enumerate(order, 1):
            fh.write(f"| {rank} | {SENSOR_COLUMNS[i]} | {SENSOR_NAMES.get(SENSOR_COLUMNS[i], '')} | "
                     f"{share[i]:.2f}% | {sal[i]:.4f} | {gs[i]:.4f} |\n")
        fh.write("\n## Method\n\n")
        fh.write("Integrated Gradients integrates `∂output/∂sensor` along a path "
                 "from a zero baseline to the real window, then sums over the "
                 "50-cycle time axis. Saliency (raw gradient magnitude) and "
                 "GradientShap (baseline-sampled) are shown as cross-checks; "
                 "agreement across all three indicates a robust ranking.\n")

    csv_path = os.path.join(args.out, "sensor_attribution.csv")
    with open(csv_path, "w") as fh:
        fh.write("sensor,meaning,ig_sum,ig_share_pct,saliency,gradshap\n")
        for i in range(len(SENSOR_COLUMNS)):
            fh.write(f'{SENSOR_COLUMNS[i]},"{SENSOR_NAMES.get(SENSOR_COLUMNS[i], "")}",'
                     f"{sensor_ig[i]:.6f},{share[i]:.4f},"
                     f"{sal[i]:.6f},{gs[i]:.6f}\n")

    print(f"\nReport written to {md_path}")
    print(f"Raw data written to {csv_path}")


if __name__ == "__main__":
    main()
