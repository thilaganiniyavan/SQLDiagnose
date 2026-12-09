# Unit tests for the error-detection and selective-classification metrics.
# Both are pure functions over probabilities, so no trained model or dataset is needed.

import numpy as np
import pytest

from evaluation.metrics import binary_detection_metrics, risk_coverage
from models.domain.labels import MODEL_CLASSES

LABELS = MODEL_CLASSES  # 7 learned classes, CORRECT at index 0


def one_hot(y, k=len(MODEL_CLASSES)) -> np.ndarray:
    p = np.zeros((len(y), k))
    p[np.arange(len(y)), y] = 1.0
    return p


def test_binary_detection_perfect_separation():
    y = [0, 1, 2, 3, 4, 1, 2, 0]
    d = binary_detection_metrics(y, one_hot(y), LABELS)
    assert d["n"] == 8
    assert d["error_rate"] == pytest.approx(0.75)
    assert d["accuracy"] == pytest.approx(1.0)
    assert d["roc_auc"] == pytest.approx(1.0)
    assert d["best_f1"] == pytest.approx(1.0)
    assert (d["tp"], d["fp"], d["tn"], d["fn"]) == (6, 0, 2, 0)


def test_binary_detection_majority_guesser_earns_no_detection_credit():
    """Always answering "erroneous" scores the error rate, not detection quality."""
    y = [0, 1, 2, 3, 4, 1, 2, 0]
    probs = np.zeros((8, len(LABELS)))
    probs[:, 0] = 0.1
    probs[:, 1] = 0.9  # argmax is always an error class, and the score is constant
    d = binary_detection_metrics(y, probs, LABELS)
    assert d["accuracy"] == pytest.approx(0.75)  # identical to the error rate
    assert d["recall"] == pytest.approx(1.0)
    assert d["precision"] == pytest.approx(0.75)
    assert d["roc_auc"] == pytest.approx(0.5)  # no discrimination whatsoever
    assert d["best_f1"] == pytest.approx(d["f1"])


def test_binary_detection_without_errors_reports_no_auc():
    y = [0, 0, 0, 0]
    d = binary_detection_metrics(y, one_hot(y), LABELS)
    assert d["error_rate"] == 0.0
    assert d["roc_auc"] is None  # undefined with a single class, and never nan
    assert d["average_precision"] == 0.0  # no positive class, so no precision to average


def test_risk_coverage_perfect_classifier_accepts_everything():
    y = [0, 1, 2, 3]
    s = risk_coverage(y, one_hot(y))
    assert s["aurc"] == pytest.approx(0.0)
    assert s["coverage_at_95_accuracy"] == pytest.approx(1.0)
    assert s["selective_accuracy"]["1.00"] == pytest.approx(1.0)


def test_risk_coverage_always_wrong_never_reaches_95():
    y = [1, 2, 3, 4]
    s = risk_coverage(y, one_hot([0, 0, 0, 0]))  # predicts CORRECT for erroneous queries
    assert s["aurc"] == pytest.approx(1.0)
    assert s["coverage_at_95_accuracy"] is None


def test_risk_coverage_abstaining_on_low_confidence_raises_accuracy():
    """Five confident correct predictions, five unconfident wrong ones."""
    probs = np.array([[0.99, 0.01]] * 5 + [[0.49, 0.51]] * 5)
    y = [0] * 10
    s = risk_coverage(y, probs)
    assert s["selective_accuracy"]["0.50"] == pytest.approx(1.0)
    assert s["selective_accuracy"]["1.00"] == pytest.approx(0.5)
    assert s["aurc"] < 0.5  # better than accepting everything
    assert 0.0 < s["coverage_at_95_accuracy"] <= 0.5
    assert len(s["curve"]) <= 51
    assert s["curve"][0][0] == pytest.approx(0.1)
