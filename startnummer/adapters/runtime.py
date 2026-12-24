"""Inference backend selection. Native imports happen only when models are loaded."""

import platform
import sys
from dataclasses import dataclass
from enum import StrEnum
from functools import lru_cache
from importlib.metadata import PackageNotFoundError, version
from pathlib import Path

from startnummer.core.batch import WorkflowError


class Backend(StrEnum):
    AUTO = "auto"
    CPU = "cpu"
    OPENVINO = "openvino"
    CUDA = "cuda"
    APPLE = "apple"


class BackendUnavailable(WorkflowError):
    """A configuration error whose message is safe to show without input data."""


def installed(package):
    try:
        version(package)
        return True
    except PackageNotFoundError:
        return False


def select_backend(requested, *, system=None, machine=None, packages=None, cuda=False):
    requested = Backend(requested)
    system, machine = system or sys.platform, machine or platform.machine()
    packages = (
        packages
        if packages is not None
        else {name for name in ("coremltools", "openvino", "onnxruntime-gpu") if installed(name)}
    )
    if requested is Backend.AUTO:
        if system == "darwin" and machine == "arm64" and "coremltools" in packages:
            return Backend.APPLE
        if cuda and "onnxruntime-gpu" in packages:
            return Backend.CUDA
        if system == "linux" and machine == "x86_64" and "openvino" in packages:
            return Backend.OPENVINO
        return Backend.CPU
    if requested is Backend.APPLE and (system != "darwin" or machine != "arm64"):
        raise BackendUnavailable("The apple backend requires native macOS on Apple silicon")
    if requested is Backend.OPENVINO and (system != "linux" or machine != "x86_64"):
        raise BackendUnavailable("The openvino backend requires Linux x86-64; install the intel extra there")
    return requested


def require_provider(ort, provider):
    if provider not in ort.get_available_providers():
        raise BackendUnavailable(f"{provider} is unavailable; install the matching device extra")


@lru_cache(maxsize=1)
def openvino_core():
    from openvino import Core

    core = Core()
    if "CPU" not in core.available_devices:
        raise BackendUnavailable("OpenVINO exposes no CPU device; check the intel installation")
    return core


class OpenVinoSession:
    """The run() boundary of an ONNX Runtime session, executed by OpenVINO on CPU."""

    def __init__(self, path):
        core = openvino_core()
        self.model = core.compile_model(core.read_model(str(path)), "CPU", {"INFERENCE_PRECISION_HINT": "f32"})
        self.request = self.model.create_infer_request()

    def run(self, output_names, inputs):
        result = self.request.infer(inputs, share_inputs=False, share_outputs=False)
        outputs = self.model.outputs if output_names is None else [self.model.output(name) for name in output_names]
        return [result[output] for output in outputs]


def openvino_session(path):
    return OpenVinoSession(path)


@dataclass
class Runtime:
    backend: Backend
    providers: list


def open_model(path, runtime, *, apple_units="CPUAndNeuralEngine"):
    """Open an ONNX model on the selected device; never falls back to another one silently."""
    if runtime.backend is Backend.OPENVINO:
        return openvino_session(path)
    import onnxruntime as ort

    providers = runtime.providers
    if runtime.backend is Backend.APPLE:
        # Steps whose size depends on the photo, such as sorting out duplicates, stay on the CPU:
        # CoreML fails on them when nothing was found.
        name, options = providers[0]
        providers = [
            (name, {**options, "MLComputeUnits": apple_units, "RequireStaticInputShapes": "1"}),
            *providers[1:],
        ]
    session = ort.InferenceSession(str(path), providers=providers)
    first = providers[0]
    expected = first[0] if isinstance(first, tuple) else first
    if expected not in session.get_providers():
        raise BackendUnavailable("The requested inference provider failed to initialize")
    return session


def available_backends(*, system=None, machine=None, packages=None, gpu=None):
    """The devices this installation can use, without importing a model runtime."""
    system, machine = system or sys.platform, machine or platform.machine()
    if packages is None:
        packages = {
            name for name in ("torch", "onnxruntime", "coremltools", "openvino", "onnxruntime-gpu") if installed(name)
        }
    if "torch" not in packages or not packages & {"onnxruntime", "onnxruntime-gpu"}:
        return []
    if gpu is None:
        # The driver's device files; WSL uses /dev/dxg.
        gpu = any(Path(path).exists() for path in ("/dev/nvidiactl", "/dev/dxg"))
    found = [Backend.CPU]
    if system == "linux" and machine == "x86_64" and "openvino" in packages:
        found.append(Backend.OPENVINO)
    if system == "linux" and gpu and "onnxruntime-gpu" in packages:
        found.append(Backend.CUDA)
    if system == "darwin" and machine == "arm64" and "coremltools" in packages:
        found.append(Backend.APPLE)
    return found


def prepare_runtime(requested, model_root):
    # GPU ONNX imports need the CUDA libraries that PyTorch loads first.
    import torch

    requested = Backend(requested)
    cuda = torch.cuda.is_available() if requested in (Backend.AUTO, Backend.CUDA) else False
    backend = select_backend(requested, cuda=cuda)
    import onnxruntime as ort

    if installed("onnxruntime-gpu"):
        ort.preload_dlls(directory="")
    if backend is Backend.CUDA:
        if not cuda:
            raise BackendUnavailable("CUDA is unavailable; check the NVIDIA driver and container GPU access")
        require_provider(ort, "CUDAExecutionProvider")
        return Runtime(backend, ["CUDAExecutionProvider", "CPUExecutionProvider"])
    if backend is Backend.APPLE:
        require_provider(ort, "CoreMLExecutionProvider")
        (model_root / "coreml").mkdir(parents=True, exist_ok=True)
        return Runtime(
            backend,
            [
                (
                    "CoreMLExecutionProvider",
                    {
                        "ModelFormat": "MLProgram",
                        "MLComputeUnits": "CPUAndNeuralEngine",
                        "ModelCacheDirectory": str(model_root / "coreml"),
                    },
                ),
                "CPUExecutionProvider",
            ],
        )
    if backend is Backend.OPENVINO:
        openvino_core()
    return Runtime(backend, ["CPUExecutionProvider"])
