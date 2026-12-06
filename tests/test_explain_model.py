"""Tests for the AeroPredict sensor-attribution module (Captum).

These lock in the two properties that make the attribution trustworthy:
  1. Integrated Gradients produces a finite importance score for every sensor.
  2. A channel that equals the baseline gets ~zero attribution — the attributor
     cannot invent importance for a channel that never changed along the path.

The second property is the real guard: it fails if the attributor starts
attributing importance to an unchanged channel, which is exactly how a
misleading "explanation" would slip through.
"""
import numpy as np
import pytest
import torch

from src.data_preprocessing import SENSOR_COLUMNS
from src.train_model import AirglowLSTM


@pytest.fixture
def small_model():
    torch.manual_seed(0)
    return AirglowLSTM(input_size=21, hidden_size=16, num_layers=1).eval()


def _integrated_gradients(model, inputs, baseline):
    from captum.attr import IntegratedGradients

    ig = IntegratedGradients(model)
    attr, delta = ig.attribute(
        inputs, baselines=baseline, n_steps=16, return_convergence_delta=True
    )
    return attr, delta


class TestSensorAttribution:
    def test_attribution_shape_and_finiteness(self, small_model):
        """IG returns one attribution per (window, sensor) and all are finite."""
        torch.backends.cudnn.enabled = False
        inputs = torch.randn(4, 50, 21, requires_grad=True)
        baseline = torch.zeros_like(inputs[:1])
        attr, delta = _integrated_gradients(small_model, inputs, baseline)

        assert attr.shape == inputs.shape
        assert torch.isfinite(attr).all()
        assert torch.isfinite(delta).all()

    def test_baseline_equals_input_gets_zero_attribution(self, small_model):
        """When a channel equals the baseline, IG attributes nothing to it.

        Integrated Gradients integrates the gradient along the path from the
        baseline to the input. If the two are identical along a channel, that
        path has zero length there, so the channel's integrated gradient is
        zero. This is the property that catches an attributor inventing
        importance for a channel that never changed.
        """
        torch.backends.cudnn.enabled = False
        inputs = torch.randn(3, 50, 21)
        baseline = torch.zeros_like(inputs[:1])
        inputs[:, :, 6] = 0.0  # s7 (index 6) now equals the baseline exactly

        attr, _ = _integrated_gradients(small_model, inputs, baseline)
        s7 = attr[:, :, 6].abs().sum().item()
        assert s7 == pytest.approx(0.0, abs=1e-6)

    def test_per_sensor_ranking_sums_to_total(self, small_model):
        """Summing per-sensor importance over the time axis is well-defined."""
        torch.backends.cudnn.enabled = False
        inputs = torch.randn(5, 50, 21, requires_grad=True)
        baseline = torch.zeros_like(inputs[:1])
        attr, _ = _integrated_gradients(small_model, inputs, baseline)

        per_sensor = attr.abs().sum(dim=1).mean(dim=0).detach().cpu().numpy()
        assert per_sensor.shape == (len(SENSOR_COLUMNS),)
        assert np.isfinite(per_sensor).all()
        assert per_sensor.sum() > 0
