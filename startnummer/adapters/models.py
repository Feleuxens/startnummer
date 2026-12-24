"""Download models and prepare reusable exports without caching any input photos."""

import fcntl
import hashlib
import json
import os
import shutil
import urllib.request
from importlib.metadata import version
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import NamedTuple

from startnummer.adapters.runtime import Backend, BackendUnavailable


class ModelFile(NamedTuple):
    url: str
    size: int
    sha256: str


_HUB = "https://huggingface.co"
# Addresses name a fixed revision, and the checksum must match before a file is used.
FILES = {
    "rtmo-s": ModelFile(
        f"{_HUB}/Xenova/RTMO-s/resolve/d8c526187f341d287753831c9c8b1ecc4855bba1/onnx/model.onnx",
        39_636_400,
        "1cd6a3517658903233e9ccb78666554862f57f0944b6886e2048093594aef4e7",
    ),
    "rtmo-m": ModelFile(
        f"{_HUB}/Xenova/RTMO-m/resolve/3aba1280472b98ee2bf663482e27e243038d23fe/onnx/model.onnx",
        89_291_929,
        "76d82c45e5c4810baf587ecf2638d15cbf7ed196afb2055e977382532021b59e",
    ),
    "yunet": ModelFile(
        f"{_HUB}/opencv/face_detection_yunet/resolve/3cc26e7f1014a5ee5d74a42acee58bafc9d0a310/"
        "face_detection_yunet_2023mar.onnx",
        232_589,
        "8f2383e4dd3cfbb4553ea8718107fc0423210dc964f9f4280604804ed2552fa4",
    ),
    # Only the recognition file: AuraFace's repository also holds a non-commercial face detector.
    "auraface": ModelFile(
        f"{_HUB}/fal/AuraFace-v1/resolve/af6d057c9b0ec4071d4c49c80e3539258798b609/glintr100.onnx",
        260_694_151,
        "a7933ea5330113b01c9b60351d8f4c33003f145d8470ac5f0e52ee2effe25c60",
    ),
    "sface": ModelFile(
        f"{_HUB}/opencv/face_recognition_sface/resolve/3d7082438a6e4551e840c9b2bb60b71e8da4b524/"
        "face_recognition_sface_2021dec.onnx",
        38_696_353,
        "0ba9fbfa01b5270c96627c4ef784da859931e02f04419c829e83484087c34e79",
    ),
}


def model_file(root, name):
    """The downloaded model; the caller holds the model-loading lock."""
    file = FILES[name]
    destination = Path(root) / "onnx" / f"{name}-{file.sha256[:12]}.onnx"
    if destination.exists():
        return destination
    destination.parent.mkdir(parents=True, exist_ok=True)
    print(f"Downloading model: {name}", flush=True)
    try:
        with TemporaryDirectory(prefix=".download-", dir=destination.parent) as temporary:
            staged = Path(temporary) / "model.onnx"
            digest, size = hashlib.sha256(), 0
            request = urllib.request.Request(file.url, headers={"User-Agent": "model-download"})
            with urllib.request.urlopen(request, timeout=60) as response, staged.open("wb") as output:
                while chunk := response.read(1024 * 1024):
                    size += len(chunk)
                    if size > file.size:
                        break
                    digest.update(chunk)
                    output.write(chunk)
            if size != file.size or digest.hexdigest() != file.sha256:
                raise BackendUnavailable(f"The downloaded {name} model does not match its checksum; try again later")
            os.replace(staged, destination)
    except OSError:
        raise BackendUnavailable(f"Could not download the {name} model; check the worker's internet access") from None
    return destination


def fixed_input_file(root, original, shape):
    """The same model for exactly one input shape; no weights change.

    CoreML rejects or runs slowly when a model leaves its input size open, and YuNet is
    published for 640 pixels only.
    """
    original = Path(original)
    digest = hashlib.sha256(original.read_bytes()).hexdigest()[:12]
    size = "x".join(str(side) for side in shape)
    destination = Path(root) / "onnx" / f"{original.stem}-{digest}-{size}.onnx"
    if destination.exists():
        return destination
    destination.parent.mkdir(parents=True, exist_ok=True)
    import onnx

    model = onnx.load(str(original))
    for dimension, side in zip(model.graph.input[0].type.tensor_type.shape.dim, shape, strict=True):
        dimension.dim_value = side
    # Recorded sizes further on belong to the old input; the runtime works them out again.
    del model.graph.value_info[:]
    for output in model.graph.output:
        output.type.tensor_type.ClearField("shape")
    with TemporaryDirectory(prefix=".resize-", dir=destination.parent) as temporary:
        staged = Path(temporary) / "model.onnx"
        onnx.save(model, str(staged))
        os.replace(staged, destination)
    return destination


def pose_model(root, backend):
    from ultralytics import YOLO

    root = Path(root).expanduser()
    root.mkdir(parents=True, exist_ok=True)
    original = root / "yolo11n-pose.pt"
    if backend not in (Backend.OPENVINO, Backend.APPLE):
        return str(original)
    package = "openvino" if backend is Backend.OPENVINO else "coremltools"
    format_name = "openvino" if backend is Backend.OPENVINO else "coreml"
    precision = 16 if backend is Backend.APPLE else 32
    options = {
        "format": format_name,
        "device": "cpu",
        "imgsz": 640,
        "batch": 1,
        "dynamic": False,
        "nms": False,
        "quantize": precision,
    }
    # Serialize downloads/exports so concurrent manual preparation cannot publish partial models.
    with (root / ".pose-export.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        YOLO(str(original))  # Download the original weights if needed.
        digest = hashlib.sha256(original.read_bytes()).hexdigest()
        signature = json.dumps(
            [digest, version("ultralytics"), version("torch"), version(package), options], sort_keys=True
        )
        key = hashlib.sha256(signature.encode()).hexdigest()[:20]
        destination = root / "exports" / f"yolo11n-pose-{format_name}-{key}"
        if backend is Backend.APPLE:
            destination = destination.with_suffix(".mlpackage")
        else:
            destination = destination.with_name(destination.name + "_openvino_model")
        if destination.exists():
            return str(destination)
        destination.parent.mkdir(parents=True, exist_ok=True)
        try:
            with TemporaryDirectory(prefix=".pose-export-", dir=destination.parent) as temporary:
                staged = Path(temporary) / original.name
                shutil.copyfile(original, staged)
                exported = Path(YOLO(str(staged)).export(**options))
                if not exported.is_dir():
                    raise ValueError("Expected a model directory")
                if not destination.exists():
                    os.replace(exported, destination)
                return str(destination)
        except Exception:
            raise BackendUnavailable(
                f"Could not export the pose model for {format_name}; check conversion dependencies"
            ) from None
