"""Check uploaded, self-contained openWakeWord classifiers in a short-lived process."""

import os
import subprocess
import sys
from pathlib import Path


def verify(path: Path) -> bool:
    """Load and score a classifier outside both the admin process and the audio worker."""
    try:
        result = subprocess.run(
            [sys.executable, "-m", __name__, str(path)],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            env={**os.environ, "OPENBLAS_NUM_THREADS": "1", "OMP_NUM_THREADS": "1"},
            timeout=15,
            check=False,
        )
    except subprocess.TimeoutExpired:
        return False
    return result.returncode == 0


def validate(path: Path) -> None:
    """Require a binary probability from an openWakeWord embedding window on the CPU."""
    import numpy as np
    from onnxruntime import InferenceSession, SessionOptions

    options = SessionOptions()
    options.intra_op_num_threads = options.inter_op_num_threads = 1
    # Loading bytes gives ONNX Runtime no directory for external tensor files.
    session = InferenceSession(
        path.read_bytes(), sess_options=options, providers=["CPUExecutionProvider"]
    )
    inputs, outputs = session.get_inputs(), session.get_outputs()
    if len(inputs) != 1 or len(outputs) != 1:
        raise ValueError("Expected one classifier input and output")
    shape = inputs[0].shape
    if (
        inputs[0].type != "tensor(float)"
        or len(shape) != 3
        or type(shape[1]) is not int
        or not 1 <= shape[1] <= 120
        or shape[2] != 96
        or len(outputs[0].shape) != 2
        or outputs[0].shape[1] != 1
    ):
        raise ValueError("Expected an openWakeWord embedding window and one score")
    result = session.run(
        None, {inputs[0].name: np.zeros((1, shape[1], 96), dtype=np.float32)}
    )[0]
    if result.shape != (1, 1) or not 0 <= float(result[0, 0]) <= 1:
        raise ValueError("Expected a single finite probability")


if __name__ == "__main__":
    validate(Path(sys.argv[1]))
