"""Album inference with a disposable process and a geometry-only review result."""

import ctypes
import fcntl
import multiprocessing
import os
import signal
import sys
import threading
import time
from collections.abc import Callable
from functools import partial
from pathlib import Path
from typing import NamedTuple
from uuid import uuid4

from pydantic import BaseModel, ConfigDict

from startnummer.adapters.cache import DEFAULT_CACHE
from startnummer.adapters.runtime import Backend, BackendUnavailable
from startnummer.app.processes import start_parent_guard
from startnummer.core.analysis_setup import AnalysisSetup, FaceModel, NumberModel, PersonModel, Task
from startnummer.core.batch import WorkflowError
from startnummer.core.interfaces import Detector, FaceEngine, OcrReader
from startnummer.core.pipeline import analyze_album
from startnummer.core.record import AnalysisRecord


class ReviewFace(BaseModel):
    model_config = ConfigDict(extra="forbid")
    subject: int
    box: tuple[int, int, int, int]
    group: str | None


class InferenceResult(BaseModel):
    model_config = ConfigDict(extra="forbid")
    records: list[AnalysisRecord]
    geometry: dict[int, list[ReviewFace]]
    backend: Backend | None = None  # the device that ran the models


def clear_image_caches(adapters):
    caches = {id(DEFAULT_CACHE): DEFAULT_CACHE}
    for adapter in adapters:
        cache = getattr(adapter, "_cache", None)
        if cache is not None:
            caches[id(cache)] = cache
    for cache in caches.values():
        cache.clear()


class InlineAnalyzer:
    """Run injected adapters; production uses ProcessAnalyzer instead."""

    def __init__(self, detector, ocr, faces=None, shirts=None, backend=None):
        self.adapters = detector, ocr, faces
        self.backend = backend
        self.shirts = shirts

    def __call__(self, album, paths, *, entry_list, on_progress, setup=None):
        geometry, groups = {}, {}

        def on_groups(clusters):
            for cluster in clusters:
                group = str(uuid4())
                for key in cluster:
                    groups[key] = group

        def on_faces(photo, subject, detections):
            geometry.setdefault(photo, []).extend(
                ReviewFace(subject=subject, box=tuple(face.box), group=groups.get((photo, subject)))
                for face in detections
            )

        try:
            records = analyze_album(
                album,
                paths,
                detector=self.adapters[0],
                ocr=self.adapters[1],
                faces=self.adapters[2],
                shirts=self.shirts,
                entry_list=entry_list,
                thresholds=(setup or AnalysisSetup()).thresholds,
                on_progress=on_progress,
                on_faces=on_faces,
                on_face_groups=on_groups,
            )
            for record in records:
                record.source_path = None
            return InferenceResult(records=records, geometry=geometry, backend=self.backend)
        finally:
            clear_image_caches(self.adapters)


def preload_gpu_runtime():
    # Importing PyTorch loads the libraries needed to import the GPU ONNX module.
    import torch

    if torch.version.cuda is None:
        raise WorkflowError("GPU inference requires a CUDA-enabled PyTorch build")
    import onnxruntime

    onnxruntime.preload_dlls(directory="")


class LoadedModels(NamedTuple):
    detector: Detector | None
    ocr: OcrReader | None
    faces: FaceEngine | None
    backend: Backend


def load_models(
    cache_mb,
    faces_enabled,
    *,
    backend="auto",
    setup: AnalysisSetup | None = None,
    tasks=frozenset(Task),
    every_detection=False,
) -> LoadedModels:
    # Native runtimes and their retained buffers belong only to the inference child.
    root = Path(os.environ.get("STARTNUMMER_MODEL_ROOT", "~/.cache/startnummer/models")).expanduser()
    root.mkdir(parents=True, exist_ok=True)
    wanted = set(tasks) if faces_enabled else set(tasks) - {Task.FACES}
    # Model libraries can download or compile into shared paths during initialization.
    with (root / ".model-load.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        return _load_models(root, cache_mb, backend, setup or AnalysisSetup(), wanted, every_detection)


def _load_models(root, cache_mb, backend, setup, tasks, every_detection):
    from startnummer.adapters.runtime import prepare_runtime

    try:
        runtime = prepare_runtime(backend, root)
        DEFAULT_CACHE.set_max_mb_bytes(cache_mb)
        print(f"Loading inference backend: {runtime.backend}", flush=True)
        return LoadedModels(
            _load_detector(root, runtime, setup) if Task.PEOPLE in tasks else None,
            _load_ocr(root, runtime, setup) if Task.NUMBERS in tasks else None,
            _load_faces(root, runtime, setup, every_detection) if Task.FACES in tasks else None,
            runtime.backend,
        )
    except ImportError:
        raise BackendUnavailable(
            "Inference dependencies are missing; sync one device extra: cpu, intel, nvidia, or apple"
        ) from None


def _load_detector(root, runtime, setup):
    from startnummer.adapters.models import fixed_input_file, model_file, pose_model
    from startnummer.adapters.runtime import open_model

    confidence = setup.thresholds.person_confidence
    if setup.person_model is not PersonModel.YOLO11N:
        from startnummer.adapters.detect.rtmo import RtmoDetector

        path = model_file(root, setup.person_model.value)
        if runtime.backend is Backend.APPLE:
            path = fixed_input_file(root, path, (1, 3, 640, 640))
        # The Neural Engine takes little of this model; the GPU is several times faster.
        return RtmoDetector(open_model(path, runtime, apple_units="ALL"), confidence)
    from startnummer.adapters.detect.yolo import YoloDetector

    mode = runtime.backend
    apple_pose = os.environ.get("STARTNUMMER_APPLE_POSE_DEVICE", "coreml")
    if mode is Backend.APPLE and apple_pose not in {"coreml", "mps"}:
        raise BackendUnavailable("STARTNUMMER_APPLE_POSE_DEVICE must be coreml or mps")
    # CoreML/OpenVINO execute through their own runtimes; preprocessing tensors stay on CPU.
    device = "cuda" if mode is Backend.CUDA else "cpu"
    if mode is Backend.APPLE and apple_pose == "mps":
        import torch

        if not torch.backends.mps.is_available():
            raise BackendUnavailable("MPS is unavailable; check the native Apple PyTorch installation")
        model, device = str(root / "yolo11n-pose.pt"), "mps"
    else:
        model = pose_model(root, mode)
    return YoloDetector(
        model=model,
        device=device,
        min_confidence=confidence,
        require_coreml_ne=mode is Backend.APPLE and apple_pose == "coreml",
    )


def _load_ocr(root, runtime, setup):
    from startnummer.adapters.ocr.rapid import EngineType, ModelType, RapidOcrReader

    mode = runtime.backend
    size = ModelType.MEDIUM if setup.number_model is NumberModel.PPOCR_MEDIUM else ModelType.SMALL
    params = {
        "Global.model_root_dir": os.environ.get("STARTNUMMER_OCR_MODEL_ROOT", str(root / "rapidocr")),
        "Det.model_type": size,
        "Rec.model_type": size,
    }
    if mode is Backend.OPENVINO:
        params.update({f"{stage}.engine_type": EngineType.OPENVINO for stage in ("Det", "Cls", "Rec")})
    if mode is Backend.CUDA:
        params["EngineConfig.onnxruntime.use_cuda"] = True
    if mode is Backend.APPLE:
        params.update(
            {
                "EngineConfig.onnxruntime.use_coreml": True,
                "EngineConfig.onnxruntime.coreml_ep_cfg.MLComputeUnits": "CPUAndNeuralEngine",
                "EngineConfig.onnxruntime.coreml_ep_cfg.ModelCacheDirectory": str(root / "coreml"),
            }
        )
    return RapidOcrReader(params=params, max_side=setup.number_image_size, text_score=setup.thresholds.number_reading)


def _load_faces(root, runtime, setup, every_detection):
    limits = {
        "min_confidence": setup.thresholds.face_confidence,
        "min_face_height": setup.thresholds.face_height,
        "every_detection": every_detection,
    }
    size = setup.face_image_size
    if setup.face_model is FaceModel.BUFFALO_L:
        from startnummer.adapters.face.insight import InsightFaceEngine
        from startnummer.adapters.models import fixed_input_file
        from startnummer.adapters.runtime import open_model, openvino_session

        def apple_session(path):
            side = 112 if Path(path).name == "w600k_r50.onnx" else size
            return open_model(fixed_input_file(root, path, (1, 3, side, side)), runtime)

        return InsightFaceEngine(
            providers=runtime.providers,
            session_factory={Backend.OPENVINO: openvino_session, Backend.APPLE: apple_session}.get(runtime.backend),
            root=str(root / ".insightface"),
            det_size=(size, size),
            **limits,
        )
    from startnummer.adapters.face.yunet import YuNetFaceEngine
    from startnummer.adapters.models import fixed_input_file, model_file
    from startnummer.adapters.runtime import open_model

    aura = setup.face_model is FaceModel.YUNET_AURAFACE
    detector = model_file(root, "yunet")
    if size != 640:
        detector = fixed_input_file(root, detector, (1, 3, size, size))
    recognizer = model_file(root, "auraface" if aura else "sface")
    if aura and runtime.backend is Backend.APPLE:
        recognizer = fixed_input_file(root, recognizer, (1, 3, 112, 112))
    return YuNetFaceEngine(
        open_model(detector, runtime),
        open_model(recognizer, runtime),
        size=size,
        normalize=aura,
        **limits,
    )


def die_with_parent(parent_pid, lifetime=None):
    if sys.platform == "linux":
        libc = ctypes.CDLL(None, use_errno=True)
        if libc.prctl(1, signal.SIGKILL, 0, 0, 0) != 0:  # PR_SET_PDEATHSIG
            raise RuntimeError("Could not bind inference lifetime to its worker")
        if os.getppid() != parent_pid:
            os._exit(1)
        if lifetime is not None:
            lifetime.close()
    else:
        guardian = start_parent_guard(lifetime)
        if os.getppid() != parent_pid:
            os._exit(1)
        return guardian


def _child(
    connection, parent_pid, factory, cache_mb, faces_enabled, album, paths, entry_list, setup=None, *, lifetime=None
):
    try:
        for name in ("STARTNUMMER_CHEVERETO_DSN", "STARTNUMMER_INTEGRATION_KEY"):
            os.environ.pop(name, None)
        _guardian = die_with_parent(parent_pid, lifetime)  # Keep the helper alive until inference exits.
        detector, ocr, faces, *backend = factory(cache_mb, faces_enabled)
        shirts = None
        if entry_list is not None and entry_list.team_numbers:
            from startnummer.adapters.detect.shirts import ShirtColours

            shirts = ShirtColours()
        result = InlineAnalyzer(detector, ocr, faces, shirts, *backend)(
            album,
            paths,
            entry_list=entry_list,
            setup=setup,
            on_progress=lambda *progress: connection.send(("progress", progress)),
        )
        # Embeddings and decoded pixels never cross this pipe.
        connection.send(("result", result.model_dump(mode="json")))
    except BaseException as exc:
        try:
            connection.send(
                ("configuration_error", str(exc))
                if isinstance(exc, BackendUnavailable)
                else ("error", type(exc).__name__)
            )
        except (BrokenPipeError, EOFError, OSError):
            pass
    finally:
        DEFAULT_CACHE.clear()
        if lifetime is not None:
            lifetime.close()
        connection.close()


class ProcessAnalyzer:
    def __init__(self, cache_mb=512, faces_enabled=True, *, factory: Callable | None = None, backend="auto"):
        self.backend = Backend(backend)
        self.cache_mb, self.faces_enabled = cache_mb, faces_enabled
        self.factory = factory
        self._current = threading.local()

    @property
    def process(self):
        return getattr(self._current, "process", None)

    def __call__(self, album, paths, *, entry_list, on_progress, setup=None):
        if self.process is not None:
            raise RuntimeError("This analyzer is already running an album")
        context = multiprocessing.get_context("spawn")
        reader, writer = context.Pipe(duplex=False)
        lifetime, lifetime_writer = context.Pipe(duplex=False)
        process = context.Process(
            target=_child,
            args=(
                writer,
                os.getpid(),
                self.factory or partial(load_models, backend=self.backend, setup=setup),
                self.cache_mb,
                self.faces_enabled,
                album,
                paths,
                entry_list,
                setup,
            ),
            kwargs={"lifetime": lifetime},
        )
        self._current.process = process
        started = False
        progress = (0, len(paths), f"loading models ({self.backend})")
        next_check = 0.0
        try:
            process.start()
            started = True
            lifetime.close()
            writer.close()
            while True:
                if reader.poll(0.2):
                    try:
                        kind, data = reader.recv()
                    except EOFError:
                        raise WorkflowError("Inference process exited without completing the album") from None
                    if kind == "progress":
                        progress = data
                        on_progress(*progress)
                        next_check = time.monotonic() + 1
                    elif kind == "error":
                        raise WorkflowError("Inference process failed; check model availability and retry")
                    elif kind == "configuration_error":
                        raise BackendUnavailable(data)
                    elif kind == "result":
                        result = InferenceResult.model_validate(data)
                        process.join(timeout=5)
                        if process.is_alive() or process.exitcode != 0:
                            raise WorkflowError("Inference process did not shut down cleanly")
                        on_progress(len(paths), len(paths), "finishing")
                        return result
                    else:
                        raise WorkflowError("Unexpected inference process response")
                elif not process.is_alive():
                    raise WorkflowError("Inference process exited without completing the album")
                if time.monotonic() >= next_check:
                    # Keep cancellation and lease fencing responsive during model loading or inference.
                    on_progress(*progress)
                    next_check = time.monotonic() + 1
        finally:
            reader.close()
            writer.close()
            lifetime.close()
            try:
                if started:
                    if process.is_alive():
                        process.terminate()
                        process.join(timeout=5)
                    if process.is_alive():
                        process.kill()
                        process.join(timeout=5)
                    if process.is_alive():
                        raise WorkflowError("Inference process could not be stopped")
            finally:
                lifetime_writer.close()
                self._current.process = None
            process.close()
