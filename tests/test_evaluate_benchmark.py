"""Tests for the per-engine C-MAPSS benchmark.

The README compared an all-window MAE against published FD001 results, which
score one prediction per engine at its last observed cycle. The sliding-window
evaluation also drops engines shorter than the window and never scores the
final window, so it cannot produce the published protocol at all.
"""

import sys
from pathlib import Path

import numpy as np
import pytest
import torch
from sklearn.preprocessing import MinMaxScaler

REPO_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO_ROOT / "src"))

pytest.importorskip("mlflow")
pytest.importorskip("matplotlib")

from data_preprocessing import SENSOR_COLUMNS  # noqa: E402
from evaluate_model import last_cycle_benchmark, nasa_score  # noqa: E402


class LastValueModel(torch.nn.Module):
    """Predicts 100 x (scaled s1 at the last timestep), so outputs are known."""

    def forward(self, x):
        return x[:, -1, :1] * 100.0


def _write_test_files(tmp_path, lengths, ruls):
    """One engine per entry; s1 at an engine's final cycle encodes its prediction."""
    rows = []
    for engine_id, n in enumerate(lengths, start=1):
        for cycle in range(1, n + 1):
            s1 = 0.0 if cycle < n else engine_id * 0.1  # last cycle carries the signal
            rows.append([engine_id, cycle, 0, 0, 0, s1] + [0.0] * 20)
    test = tmp_path / "test_FD001.txt"
    test.write_text("\n".join(" ".join(str(v) for v in r) for r in rows))
    rul = tmp_path / "RUL_FD001.txt"
    rul.write_text("\n".join(str(r) for r in ruls))
    return str(test), str(rul)


@pytest.fixture
def identity_scaler():
    scaler = MinMaxScaler()
    data = np.zeros((2, len(SENSOR_COLUMNS)))
    data[1, :] = 1.0
    return scaler.fit(data)


def test_scores_one_prediction_per_engine_including_short_ones(tmp_path, identity_scaler):
    # Engine 2 is shorter than the 50-cycle window: the sliding-window
    # evaluation drops it; the benchmark must pad and score it.
    test, rul = _write_test_files(tmp_path, lengths=[60, 30, 55], ruls=[10, 20, 30])

    result = last_cycle_benchmark(LastValueModel(), test, rul, identity_scaler)

    assert result["n_engines"] == 3
    assert result["n_padded"] == 1
    # Predictions are 10, 20, 30: exactly the true RUL.
    assert result["rmse"] == pytest.approx(0.0, abs=1e-4)
    assert result["mae"] == pytest.approx(0.0, abs=1e-4)


def test_caps_true_rul_like_the_training_target(tmp_path, identity_scaler):
    test, rul = _write_test_files(tmp_path, lengths=[60], ruls=[200])

    result = last_cycle_benchmark(LastValueModel(), test, rul, identity_scaler)

    # Prediction 10; capped truth 125, uncapped 200.
    assert result["rmse"] == pytest.approx(115.0, abs=1e-3)
    assert result["rmse_uncapped"] == pytest.approx(190.0, abs=1e-3)


def test_rejects_a_mismatched_rul_file(tmp_path, identity_scaler):
    test, rul = _write_test_files(tmp_path, lengths=[60, 60], ruls=[10])

    with pytest.raises(ValueError, match="RUL values"):
        last_cycle_benchmark(LastValueModel(), test, rul, identity_scaler)


def test_nasa_score_penalises_late_predictions_more():
    early = nasa_score(np.array([90.0]), np.array([100.0]))
    late = nasa_score(np.array([110.0]), np.array([100.0]))
    assert late > early > 0
    assert nasa_score(np.array([5.0]), np.array([5.0])) == 0.0
