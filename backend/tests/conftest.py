import os
import shutil
import stat
import sys
import tempfile
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

# Host-level workbench/data-root env (required by the real Windows deployment)
# must not leak into the suite.  Clear them before ``app`` is imported so
# import-time defaults (``generation.engines.DEFAULT_TELA_DOCTOR_EXECUTABLE``,
# ``audio.timeline.DEFAULT_OUTPUT_ROOTS``) resolve to the generic defaults,
# exactly as on a clean developer machine.
_HOST_ROOT_ENV_VARS = (
    "TELA_WORKBENCH_ROOT",
    "TELA_DATA_ROOT",
    "TELA_PATH_ALIAS_ROOT",
)
for _name in _HOST_ROOT_ENV_VARS:
    os.environ.pop(_name, None)

from app.core.auth import provision  # noqa: E402
from app.core.config import Settings  # noqa: E402
from app.main import create_app  # noqa: E402


def _snapshot_anchor_names(directory: Path) -> set[str] | None:
    try:
        return {entry.name for entry in directory.iterdir()}
    except OSError:
        return None


def _is_reparse_entry(path: Path, info: os.stat_result) -> bool:
    if os.path.islink(path):
        return True
    isjunction = getattr(os.path, "isjunction", None)
    if callable(isjunction):
        try:
            if isjunction(path):
                return True
        except OSError:
            pass
    attrs = getattr(info, "st_file_attributes", 0)
    flag = getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0x400)
    return bool(attrs & flag)


def _link_target_abs(path: Path) -> str | None:
    try:
        target = os.readlink(path)
    except OSError:
        try:
            target = os.path.realpath(path)
        except OSError:
            return None
    for prefix in ("\\\\?\\", "\\??\\"):
        if target.startswith(prefix):
            target = target[len(prefix) :]
            break
    if not target:
        return None
    try:
        if not os.path.isabs(target):
            target = os.path.join(os.path.dirname(os.path.abspath(str(path))), target)
        return os.path.abspath(target)
    except (OSError, ValueError):
        return None


def _target_within(path: Path, root: Path) -> bool:
    target = _link_target_abs(path)
    if target is None:
        return False
    root_abs = os.path.abspath(str(root))
    target_norm = os.path.normcase(target).rstrip("\\/")
    root_norm = os.path.normcase(root_abs).rstrip("\\/")
    if not root_norm:
        return False
    return target_norm == root_norm or target_norm.startswith(root_norm + os.sep)


def _cleanup_new_test_anchors(
    anchor_parent: Path, before_names: set[str] | None, tmp_root: Path
) -> int:
    """Remove only new ``root-*`` anchors that point inside this test's tmp_path."""
    if before_names is None:
        return 0
    after_names = _snapshot_anchor_names(anchor_parent)
    if after_names is None:
        return 0
    removed = 0
    for name in sorted(after_names - before_names):
        if not name.startswith("root-"):
            continue
        path = anchor_parent / name
        try:
            info = os.lstat(path)
            if not _is_reparse_entry(path, info):
                continue
            if not _target_within(path, tmp_root):
                continue
            if stat.S_ISDIR(info.st_mode) and not stat.S_ISLNK(info.st_mode):
                os.rmdir(path)
            else:
                os.unlink(path)
            removed += 1
        except OSError:
            pass
    return removed


def _ascii_temp_base_candidates() -> list[Path]:
    candidates: list[Path] = []
    try:
        candidates.append(Path(tempfile.gettempdir()))
    except Exception:
        pass
    try:
        candidates.append(Path.cwd())
    except Exception:
        pass
    if os.name != "nt":
        candidates.append(Path("/tmp"))
    for candidate in list(candidates):
        try:
            anchor = Path(candidate.anchor)
        except Exception:
            continue
        if os.name == "nt" and anchor.drive.upper() == "C:":
            continue
        candidates.append(anchor)
    return candidates


@pytest.fixture
def ascii_tmp():
    """Isolated ASCII-only temporary directory (independent of pytest basetemp)."""
    seen: set[str] = set()
    for base in _ascii_temp_base_candidates():
        text = str(base)
        if not text.isascii() or text in seen:
            continue
        seen.add(text)
        try:
            path = Path(tempfile.mkdtemp(prefix="tela-ascii-", dir=text))
        except OSError:
            continue
        if str(path).isascii():
            try:
                yield path
            finally:
                shutil.rmtree(path, ignore_errors=True)
            return
        shutil.rmtree(path, ignore_errors=True)
    pytest.skip("no writable ASCII temp directory available")


# Machine/service env vars set by scripts/windows/env.ps1 (or a Windows launcher)
# that would otherwise leak into tests on the real host (e.g. running pytest after
# dot-sourcing env.ps1 enables the real Whisper/voice-clone adapters).  The
# host workbench/data-root vars are included too.  Tests set the vars they need
# with monkeypatch; the conftest keeps each test hermetic.
_HOST_FEATURE_ENV_VARS = (
    *_HOST_ROOT_ENV_VARS,
    "TELA_WHISPER_CMD",
    "TELA_WHISPER_TIMEOUT",
    "TELA_WHISPER_MODEL",
    "TELA_WHISPER_MODEL_DIR",
    "TELA_WHISPER_HF_HUB",
    "TELA_WHISPER_DEVICE",
    "TELA_WHISPER_COMPUTE_TYPE",
    "TELA_WHISPER_BEAM_SIZE",
    "TELA_WHISPER_LANGUAGE",
    "TELA_AUDIO_ADAPTER_MODE",
    "TELA_MUSIC_ADAPTER_MODE",
    "TELA_SFX_ADAPTER_MODE",
    "TELA_TTS_ADAPTER_MODE",
    "TELA_VOICE_DESIGN_ADAPTER_MODE",
    "TELA_VOICE_CLONE_ADAPTER_MODE",
    "TELA_TRAINING_ADAPTER",
    "TELA_TRAINER_ADAPTER",
    "TELA_EVALUATOR_ADAPTER",
    "TELA_BAKER_ADAPTER",
    "TELA_VOICE_CLONE_CMD",
    "TELA_VOICE_CLONE_CMD_TIMEOUT",
    "TELA_VOICE_CLONE_PROVIDER",
    "TELA_VOICE_CLONE_MODEL",
    "TELA_QWEN_TTS_CLONE_TEXT",
    "TELA_QWEN_TTS_CLONE_REF_TEXT",
    "TELA_QWEN_TTS_CLONE_REF_AUDIO",
    "TELA_QWEN_TTS_CLONE_LANGUAGE",
    "TELA_QWEN_TTS_CLONE_X_VECTOR_ONLY",
    "TELA_QWEN_TTS_CLONE_MODEL_DIR",
    "TELA_QWEN_TTS_CLONE_CMD",
    "TELA_TTS_CMD",
    "TELA_VOICE_DESIGN_CMD",
    "TELA_LOG_ENABLED",
    "TELA_LOG_DIR",
    "TELA_LOG_LEVEL",
    "TELA_LOG_ROTATION",
    "TELA_LOG_MAX_BYTES",
    "TELA_LOG_BACKUP_COUNT",
    "TELA_LOG_RETENTION_DAYS",
    "TELA_GPU_METRICS",
    "TELA_GPU_METRICS_TIMEOUT",
    "TELA_GPU_METRICS_TTL",
    "TELA_GPU_HISTORY_RETENTION_HOURS",
    "TELA_GPU_HISTORY_MAX_SAMPLES",
    "TELA_GPU_HISTORY_INTERVAL_SEC",
    "TELA_GPU_HISTORY_MIN_INTERVAL_SEC",
    "TELA_NVIDIA_SMI",
    "TELA_SERVE_PREFLIGHT",
    "TELA_BACKUP_ROOT",
    "TELA_BACKUP_RETENTION_DAYS",
    "TELA_BACKUP_KEEP_MIN",
    "TELA_BACKUP_MAX_TOTAL_BYTES",
    "TELA_BACKUP_SCRIPT",
    "TELA_BACKUP_TIMEOUT",
    "TELA_CSCAN_SCRIPT",
    "TELA_CSCAN_TIMEOUT",
    "TELA_CSCAN_ALERT_THRESHOLD",
    "TELA_CSCAN_ALERT_ON_NEW_FINDINGS",
    "TELA_POWERSHELL",
    "TELA_PROVIDER_AUTOREGISTER",
    "TELA_OLLAMA_URL",
    "OLLAMA_HOST",
    "TELA_OLLAMA_MODELS",
    "TELA_OLLAMA_VISION_MODELS",
    "TELA_OLLAMA_PROBE_TIMEOUT",
    "TELA_OLLAMA_KEEP_ALIVE",
    "TELA_OLLAMA_THINK",
    "TELA_OLLAMA_OPTIONS",
    "TELA_OLLAMA_TEMPERATURE",
    "TELA_OLLAMA_TOP_P",
    "TELA_OLLAMA_TOP_K",
    "TELA_OLLAMA_NUM_CTX",
    "TELA_OLLAMA_NUM_PREDICT",
    "TELA_OLLAMA_SEED",
    "TELA_OLLAMA_REPEAT_PENALTY",
    "TELA_OLLAMA_TIMEOUT",
    "TELA_OLLAMA_RETRIES",
    "TELA_OLLAMA_RETRY_BACKOFF",
    "TELA_ONLINE_PROVIDERS",
    "TELA_ONLINE_PROVIDER_TIMEOUT",
    "TELA_ONLINE_PROBE_TIMEOUT",
    "TELA_OPENAI_COMPATIBLE_BASE_URL",
    "TELA_OPENAI_COMPATIBLE_MODELS",
    "TELA_OPENAI_COMPATIBLE_VISION_MODELS",
    "TELA_OPENAI_COMPATIBLE_API_KEY_ENV",
    "TELA_OPENAI_COMPATIBLE_API_KEY",
    "TELA_OPENAI_COMPATIBLE_PROVIDER_ID",
    "TELA_OPENAI_COMPATIBLE_TIMEOUT",
    "TELA_STRATA_BASE_URL",
    "TELA_STRATA_URL",
    "TELA_STRATA_PROVIDER_URL",
    "TELA_PROVIDER_STRATA_BASE_URL",
    "TELA_STRATA_API_KEY",
    "TELA_STRATA_API_KEY_ENV",
    "TELA_STRATA_API_KEY_FILE",
    "TELA_STRATA_STATE_FILE",
    "TELA_STRATA_INSTANCE_DIR",
    "TELA_STRATA_INSTANCES_DIR",
    "TELA_STRATA_INSTANCE_FILE",
    "TELA_STRATA_MODELS",
    "TELA_STRATA_VISION_MODELS",
    "TELA_STRATA_PROBE_TIMEOUT",
    "TELA_STRATA_TIMEOUT",
    "TELA_STRATA_RETRIES",
    "TELA_STRATA_RETRY_BACKOFF",
    "TELA_STRATA_THINK",
    "TELA_VLM_THINK",
    "TELA_VLM_OPTIONS",
    "TELA_VLM_RETRIES",
    "TELA_TRANSLATION_ADAPTER_MODE",
    "TELA_TRANSLATION_BASE_URL",
    "TELA_TRANSLATION_MODEL",
    "TELA_TRANSLATION_THINK",
    "TELA_TRANSLATION_OPTIONS",
    "TELA_TRANSLATION_TEMPERATURE",
    "TELA_TRANSLATION_NUM_PREDICT",
    "TELA_TRANSLATION_NUM_CTX",
    "TELA_TRANSLATION_TIMEOUT",
    "TELA_TRANSLATION_RETRIES",
    "TELA_TRANSLATION_RETRY_BACKOFF",
    "TELA_TRANSLATION_API_KEY_ENV",
    "TELA_TRANSLATION_API_KEY",
    "TELA_TRANSLATION_ALLOW_ONLINE",
    "TELA_TRANSLATION_LOCAL_ONLY",
    "TELA_TRANSLATION_MAX_CHARS",
    "TELA_TRANSLATION_MAX_BATCHES",
    "TELA_TRANSLATION_BATCH_MAX_CHARS",
    "TELA_TRANSLATION_BATCH_MAX_LINES",
    "TELA_TRANSLATION_PROVIDER",
    "TELA_AUDIO_ALLOW_ONLINE",
    "TELA_LIPSYNC_BACKEND",
    "TELA_LIPSYNC_CMD",
    "TELA_LIPSYNC_ADAPTER_MODE",
    "TELA_LIPSYNC_CMD_TIMEOUT",
    "TELA_LIPSYNC_CMD_WORKDIR",
    "TELA_LIPSYNC_OUT_EXT",
    "TELA_LIPSYNC_MAX_VIDEO_BYTES",
    "TELA_LIPSYNC_PROVIDER",
    "TELA_LIPSYNC_MODEL",
    "TELA_LIPSYNC_MODEL_SNAPSHOT",
    "TELA_LIPSYNC_DEVICE",
    "TELA_WAV2LIP_DIR",
    "TELA_WAV2LIP_CHECKPOINT",
    "TELA_YUNET_MODEL",
    "TELA_LIPSYNC_ORPHAN_GRACE_SEC",
    "TELA_TRANSLATION_GLOSSARY_MODE",
    "TELA_TRANSLATION_GLOSSARY_REPAIR_ATTEMPTS",
    "TELA_TRANSLATION_BACKCHECK",
    "TELA_TRANSLATION_BACKCHECK_MIN_SIMILARITY",
    "TELA_TRANSLATION_BACKCHECK_ENFORCE",
    "TELA_FFMPEG",
    "TELA_FFPROBE",
    "TELA_FRONTEND_DIST",
    "TELA_COMFYUI_BASE_URL",
    "TELA_COMFYUI_URL",
    "TELA_COMFYUI_TIMEOUT",
    "TELA_COMFYUI_STATUS_TIMEOUT",
    "TELA_COMFYUI_DOWNLOAD_TIMEOUT",
    "TELA_COMFYUI_POLL_TIMEOUT",
    "TELA_COMFYUI_JOB_TIMEOUT",
    "TELA_COMFYUI_CLIENT_ID",
    "TELA_COMFYUI_MAX_IMAGES",
    "TELA_COMFYUI_ALLOW_REMOTE",
    "TELA_IMAGE_PRESETS_DIR",
    "TELA_IMAGE_HISTORY_RECONCILE_LIMIT",
    "TELA_FACE_SWAP_PYTHON",
    "TELA_FACE_SWAP_SCENEDETECT_PYTHON",
    "TELA_FACE_SWAP_QA_PYTHON",
    "TELA_FACE_SWAP_DETECTOR_PATH",
    "TELA_FACE_SWAP_POLL_INTERVAL",
    "TELA_FACE_SWAP_POLL_TIMEOUT",
    "TELA_FACE_SWAP_CUT_TIMEOUT",
    "TELA_FACE_SWAP_QA_TIMEOUT",
    "TELA_FACE_SWAP_QA_OUTSIDE_MAX",
    "TELA_FACE_SWAP_KEEP_WORKDIR",
    "TELA_REVIEWS_VLM_PROFILE",
)


@pytest.fixture(autouse=True)
def _isolate_host_feature_env(monkeypatch):
    for name in _HOST_FEATURE_ENV_VARS:
        monkeypatch.delenv(name, raising=False)


@pytest.fixture(autouse=True)
def _cleanup_windows_alias_anchors(tmp_path):
    """Remove ``.tela-path-aliases`` anchors created by a test on Windows.

    The real Windows test host has its TEMP under a non-ASCII data root
    (``D:\\TelaStudio\\temp``), so pytest ``tmp_path`` alias roots get an
    ASCII junction anchor on the drive root. Tests must not leave those
    behind when ``TEMP`` changes or the temp dir disappears.
    """
    if sys.platform != "win32":
        yield
        return
    drive = os.path.splitdrive(str(tmp_path))[0]
    if not drive or drive.upper() == "C:":
        yield
        return
    anchor_parent = Path(drive + "\\.tela-path-aliases")
    existed = anchor_parent.exists()
    before = set() if not existed else _snapshot_anchor_names(anchor_parent)
    yield
    _cleanup_new_test_anchors(anchor_parent, before, tmp_path)
    if not existed and before is not None:
        try:
            anchor_parent.rmdir()
        except OSError:
            pass


@pytest.fixture
def client(tmp_path):
    with TestClient(create_app(Settings(data_root=tmp_path))) as client:
        with client.app.state.db.write() as db:
            for table, fields, vals in [
                ("series", "id", "'a'"),
                ("episode", "id,series_id", "'e','a'"),
                ("shot", "id,episode_id", "'s','e'"),
                ("prompt_task", "id,shot_id,type", "'p','s','video'"),
                ("job", "id,series_id", "'j','a'"),
            ]:
                db.execute(f"INSERT INTO {table}({fields}) VALUES({vals})")
            provision(
                db,
                "writer",
                ["produce", "read"],
                lambda t: client.headers.update({"Authorization": "Bearer " + t}),
                ["a"],
            )
        yield client
