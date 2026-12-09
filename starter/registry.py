from pathlib import Path
import shutil
import tempfile

from harness.contracts import atomic_text, file_hash, read_json, tree_hash, write_json
# Giữ nguyên tên smoke ở mức module: test thay hàm này bằng bản giả.
# Cho sẵn thêm: harness.registry_ops.snapshot(registry_dir, version) kiểm schema
# state, checksum memory và manifest <version>.sha256.json; harness.contracts có
# file_hash, tree_hash, write_json, atomic_text; tools.lock có verify.
from harness.registry_ops import ReleaseBlocked, smoke, smoke_label, snapshot
from tools import lock as candidate_lock


def _require_smoke_pass(result: object) -> dict:
    if (
        not isinstance(result, dict)
        or type(result.get("passed")) is not int
        or type(result.get("total")) is not int
        or result["total"] != 3
        or result["passed"] != 3
    ):
        raise ReleaseBlocked(f"Smoke test chưa đạt 3/3: {result!r}")
    return result


def release(version: str, gate_report: Path, lock: Path, approve: bool) -> dict:
    """Nhận phiên bản v1, đường dẫn biên bản gate, lock và phê duyệt tường minh.

    lock là <workspace>/results/lock.json, vì vậy workspace = lock.parent.parent
    và registry = workspace/"versions". Trình tự:

    1. Chặn khi approve khác True hoặc version khác "v1".
    2. tools.lock.verify(workspace, lock) xác minh ứng viên và PREREG còn khớp.
    3. Biên bản gate phải ACCEPT, exit_code 0, lock_hash bằng file_hash(lock),
       cand_hash và prereg_hash khớp lock.
    4. Chép candidates/<tên trong lock> sang thư mục tạm, ghi lại
       state.json.memory_sha256 = file_hash(memory.jsonl).
    5. smoke(thư mục tạm, workspace) trả {"passed": 3, "total": 3} mới đi tiếp.
    6. Tạo versions/v1 (đã có mà tree_hash khác thì chặn), ghi
       versions/v1.sha256.json = {"snapshot_hash": ...}, rồi atomic_text ACTIVE.

    Trả {"active": "v1", "smoke": "3/3", "snapshot_hash": ...}; smoke là chuỗi
    do smoke_label tạo. Mọi điều kiện không đạt ném ReleaseBlocked và giữ
    ACTIVE. Ví dụ smoke 2/3 chặn phát hành v1.

    Xem docs/GUIDE.md § CP5, docs/CONTRACTS.md § Registry.
    """
    if approve is not True:
        raise ReleaseBlocked("Cần phê duyệt tường minh (approve=True) để phát hành")
    if version != "v1":
        raise ReleaseBlocked(f"Chỉ hỗ trợ phát hành phiên bản v1, nhận được: {version!r}")

    gate_report = Path(gate_report)
    lock = Path(lock)
    workspace = lock.parent.parent
    registry = workspace / "versions"

    try:
        locked = candidate_lock.verify(workspace, lock)
        actual_lock_hash = file_hash(lock)
        report = read_json(gate_report)
    except (OSError, ValueError, KeyError, TypeError) as exc:
        raise ReleaseBlocked(f"Không xác minh được lock hoặc biên bản gate: {exc}") from exc

    if (
        not isinstance(report, dict)
        or report.get("decision") != "ACCEPT"
        or type(report.get("exit_code")) is not int
        or report.get("exit_code") != 0
        or report.get("lock_hash") != actual_lock_hash
        or report.get("cand_hash") != locked.get("cand_hash")
        or report.get("prereg_hash") != locked.get("prereg_hash")
    ):
        raise ReleaseBlocked("Biên bản gate không đạt ACCEPT hoặc không khớp lock")

    try:
        cand_src = candidate_lock.candidate_path(workspace, locked["candidate"])
    except (OSError, ValueError, KeyError, TypeError) as exc:
        raise ReleaseBlocked(f"Ứng viên không hợp lệ: {exc}") from exc

    with tempfile.TemporaryDirectory() as tmp_dir:
        staged = Path(tmp_dir) / version
        try:
            shutil.copytree(cand_src, staged)
            state_path = staged / "state.json"
            state = read_json(state_path)
            if state.get("state_schema") != 1 or state.get("trace_schema") != 1:
                raise ReleaseBlocked("Schema state không tương thích")
            state["memory_sha256"] = file_hash(staged / "memory.jsonl")
            write_json(state_path, state)
            snapshot_hash = tree_hash(staged)
        except ReleaseBlocked:
            raise
        except (OSError, ValueError, KeyError, TypeError) as exc:
            raise ReleaseBlocked(f"Không chuẩn bị được snapshot ứng viên: {exc}") from exc

        try:
            smoke_result = _require_smoke_pass(smoke(staged, workspace))
        except ReleaseBlocked:
            raise
        except Exception as exc:
            raise ReleaseBlocked(f"Lỗi khi chạy smoke test: {exc}") from exc

        dest = registry / version
        if dest.exists() or dest.is_symlink():
            if dest.is_symlink() or not dest.is_dir():
                raise ReleaseBlocked("Thư mục versions/v1 không hợp lệ")
            try:
                existing_hash = tree_hash(dest)
            except (OSError, ValueError) as exc:
                raise ReleaseBlocked(f"Không đọc được versions/v1 hiện có: {exc}") from exc
            if existing_hash != snapshot_hash:
                raise ReleaseBlocked("versions/v1 đã tồn tại với nội dung khác")
        else:
            try:
                shutil.copytree(staged, dest)
            except OSError as exc:
                raise ReleaseBlocked(f"Không ghi được versions/v1: {exc}") from exc

        try:
            write_json(registry / f"{version}.sha256.json", {"snapshot_hash": snapshot_hash})
            snapshot(registry, version)
            atomic_text(registry / "ACTIVE", f"{version}\n")
        except ReleaseBlocked:
            raise
        except (OSError, ValueError) as exc:
            raise ReleaseBlocked(f"Không cập nhật được registry: {exc}") from exc

    return {
        "active": version,
        "smoke": smoke_label(smoke_result),
        "snapshot_hash": snapshot_hash,
    }


def rollback(to: str, registry_dir: Path) -> dict:
    """Nhận phiên bản đích và thư mục registry, trả biên bản khôi phục.

    snapshot(registry_dir, to) kiểm snapshot và state trước, sau đó
    smoke(đường dẫn snapshot) phải đạt, cuối cùng mới đổi ACTIVE nguyên tử bằng
    atomic_text. registry_dir có thể là bản nháp ngoài versions/, smoke mặc
    định lấy tác vụ từ workspace của lab. Trả active, smoke (chuỗi "3/3"),
    state_restored, state_sha256 (file_hash của state.json), memory_sha256
    (giá trị trong state). Nếu ACTIVE đã đúng đích, không ghi lại con trỏ và
    trả cùng biên bản. Snapshot thiếu, lỗi schema hoặc smoke trượt gây
    ReleaseBlocked. Ví dụ v1 về v0 cho active="v0", state_restored=True.

    Xem docs/GUIDE.md § CP5, docs/CONTRACTS.md § Registry.
    """
    registry_dir = Path(registry_dir)
    path, state = snapshot(registry_dir, to)

    try:
        smoke_result = _require_smoke_pass(smoke(path))
    except ReleaseBlocked:
        raise
    except Exception as exc:
        raise ReleaseBlocked(f"Lỗi khi chạy smoke test khi rollback: {exc}") from exc

    active_path = registry_dir / "ACTIVE"
    try:
        current = active_path.read_text(encoding="utf-8").strip() if active_path.is_file() else ""
        if current != to:
            atomic_text(active_path, f"{to}\n")
        state_sha256 = file_hash(path / "state.json")
    except OSError as exc:
        raise ReleaseBlocked(f"Không cập nhật được ACTIVE khi rollback: {exc}") from exc

    return {
        "active": to,
        "smoke": smoke_label(smoke_result),
        "state_restored": True,
        "state_sha256": state_sha256,
        "memory_sha256": state["memory_sha256"],
    }
