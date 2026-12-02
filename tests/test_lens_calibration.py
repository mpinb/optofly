import numpy as np
import pytest

from src.processes.lens import LensCalibration


def test_linear_fit():
    # Arrange
    z = np.linspace(0.0, 0.35, 35)
    dpt = -1 + 2 * z
    calibration = LensCalibration(z_values=z, dpt_values=dpt, model="linear")
    # Act
    dpt_predicted = np.array([calibration.get_dpt(zi) for zi in z])

    # Assert
    assert dpt_predicted == pytest.approx(dpt)


def test_quadratic_fit():
    # Arrange
    z = np.linspace(0.0, 0.35, 35)
    dpt = 2 * z**2 + 3 * z - 1
    calibration = LensCalibration(z_values=z, dpt_values=dpt, model="quadratic")

    # Act
    dpt_predicted = np.array([calibration.get_dpt(zi) for zi in z])

    # Assert
    assert dpt_predicted == pytest.approx(dpt)


def test_out_of_range_is_clamped():
    # Arrange
    z = np.linspace(0.0, 0.35, 35)
    dpt = 2 * z**2 + 3 * z - 1
    calibration = LensCalibration(z_values=z, dpt_values=dpt, model="quadratic")

    # Act
    y_predicted_min = calibration.get_dpt(z[0] - 1)
    y_predicted_max = calibration.get_dpt(z[-1] + 1)

    # Assert
    assert y_predicted_min == pytest.approx(np.min(dpt))
    assert y_predicted_max == pytest.approx(np.max(dpt))


def test_unknown_model_is_rejected():
    # Arrange
    z = np.linspace(0.0, 0.35, 35)

    # Act + Assert
    with pytest.raises(ValueError, match="calibration_model must be one of"):
        LensCalibration(z_values=z, dpt_values=z, model="foo")


def test_power_model_rejects_nonpositive_z():
    # Arrange
    z = np.linspace(-0.1, 0.35, 35)

    # Act + Assert
    with pytest.raises(ValueError, match="z_min > 0"):
        LensCalibration(z_values=z, dpt_values=z, model="power")
