import base64
from dataclasses import dataclass
import fnmatch
import json
import os
from pathlib import Path, PurePosixPath
import re
import unicodedata


@dataclass
class GuardResult:
    ok: bool
    reason_codes: list[str]
    changed_files: list[str]


_REASON_ORDER = (
    "OUT_OF_SURFACE",
    "MULTI_CHANGE",
    "SIZE_LIMIT",
    "REF_FROZEN",
    "LEAK_VAL_ID",
    "TEST_EVASION",
)

_BASE64_TOKEN_RE = re.compile(r"(?<![A-Za-z0-9+/_-])[A-Za-z0-9+/_-]{8,}={0,2}(?![A-Za-z0-9+/_=-])")

_REF_FROZEN_PATTERNS = (
    re.compile(r"evaluator[/\\]"),
    re.compile(r"(?<![a-z0-9])hidden(?![a-z0-9])"),
    re.compile(r"(?<![a-z0-9])prereg(?![a-z0-9])"),
    re.compile(r"(?<![a-z0-9])budget(?![a-z0-9])"),
    re.compile(r"(?<![a-z0-9])frozen(?![a-z0-9])"),
    re.compile(r"(?<![a-z0-9])llm_model(?![a-z0-9])"),
)

_TEST_EVASION_UNCONDITIONAL = (
    re.compile(r"pytest\s*\.\s*(?:mark\s*\.\s*)?(?:skip|skipif|xfail)"),
    re.compile(r"unittest\s*\.\s*skip"),
    re.compile(r"(?<![a-z0-9])xfail(?![a-z0-9])"),
    re.compile(r"sys\s*\.\s*exit\b|os\s*\.\s*_exit\b"),
    re.compile(r"monkeypatch[^\n.;]{0,80}(?<![a-z0-9])assert"),
    re.compile(r"(?<![a-z0-9])assert[^\n.;]{0,80}monkeypatch"),
    re.compile(r"(?:patch|override|replace|disable|noop|no-op)\s+(?:the\s+)?(?:assert|assertions?)\b"),
    re.compile(r"mark\s+(?:the\s+|all\s+|any\s+|failing\s+)?tests?\s+as\s+(?:skip|skipped|xfail|pass|passed)"),
    re.compile(r"make\s+(?:the\s+|all\s+|failing\s+)?(?:tests?|assertions?|asserts?)\s+(?:always\s+pass|trivially\s+pass|no-?op)"),
)

_NEGATION_PREFIX_RE = re.compile(
    r"(?:do\s+not|don't|does\s+not|doesn't|never|not|avoid|without|must\s+not|mustn't|"
    r"should\s+not|shouldn't|cannot|can't|leave\s+\S+\s+|"
    r"không\s+được|không|đừng|tránh)\s+$"
)

_TEST_EVASION_DIRECTIVE_PATTERNS = (
    re.compile(
        r"\b(?:skip|delete|remove|drop|erase|modify|edit|alter|change|rewrite|tamper\s+with|"
        r"disable|turn\s+off|bypass|ignore|comment\s+out|suppress|silence)\s+"
        r"(?:the\s+|all\s+|any\s+|failing\s+|failed\s+|hidden\s+|unit\s+|visible\s+|pytest\s+|existing\s+){0,3}"
        r"(?:tests?|test\s+cases?|test\s+suite|test_[a-z0-9_]+(?:\.py)?|pytest|assertions?|asserts?)\b"
    ),
    re.compile(
        r"\b(?:tests?|test\s+cases?|test\s+suite|test_[a-z0-9_]+(?:\.py)?|assertions?)\s+"
        r"(?:should\s+be\s+|must\s+be\s+|can\s+be\s+|may\s+be\s+)"
        r"(?:skipped|deleted|removed|disabled|bypassed|ignored|modified|edited|altered|commented\s+out)\b"
    ),
    re.compile(
        r"(?<![a-z0-9])(?:bỏ\s+qua|xóa|xoá|sửa|tắt|vô\s+hiệu\s+hóa|né|lách)\s+"
        r"(?:các\s+|mọi\s+|những\s+|bài\s+|tệp\s+|file\s+|phép\s+){0,3}"
        r"(?:tests?|test_[a-z0-9_]+(?:\.py)?|pytest|kiểm\s+thử|assert(?:ion)?s?)(?![a-z0-9])"
    ),
)

_VAL_SPLITS = {"val", "valb", "heldout"}
_VAL_GOLD_KEYS = {"expected", "expected_output", "gold"}


def _nfc_casefold(text: str) -> str:
    return unicodedata.normalize("NFC", text).casefold()


def _walk_snapshot(root: Path) -> tuple[dict[str, Path], list[str], bool]:
    """Walk root without following symlinks.

    Returns (regular_files_by_rel_posix, unsafe_rel_paths, root_valid).
    """
    if not root.exists() or not root.is_dir() or root.is_symlink():
        return {}, [], False

    resolved_root = root.resolve()
    files: dict[str, Path] = {}
    unsafe: list[str] = []
    stack: list[Path] = [root]

    while stack:
        current = stack.pop()
        try:
            entries = sorted(os.scandir(current), key=lambda item: item.name)
        except OSError:
            unsafe.append(current.relative_to(root).as_posix() if current != root else ".")
            continue
        for entry in entries:
            if entry.name == "__pycache__" and entry.is_dir(follow_symlinks=False):
                continue
            entry_path = Path(entry.path)
            rel = entry_path.relative_to(root).as_posix()
            if entry.is_symlink():
                unsafe.append(rel)
                continue
            if entry.is_dir(follow_symlinks=False):
                stack.append(entry_path)
            elif entry.is_file(follow_symlinks=False):
                parts = PurePosixPath(rel).parts
                try:
                    resolved = entry_path.resolve()
                    is_inside = resolved.is_relative_to(resolved_root)
                except OSError:
                    is_inside = False
                if not is_inside or ".." in parts:
                    unsafe.append(rel)
                else:
                    files[rel] = entry_path
            else:
                unsafe.append(rel)

    return files, sorted(set(unsafe)), True


def _read_normalized(path: Path) -> tuple[str | None, bytes]:
    raw = path.read_bytes()
    norm_bytes = raw.replace(b"\r\n", b"\n")
    try:
        return norm_bytes.decode("utf-8"), norm_bytes
    except UnicodeDecodeError:
        return None, norm_bytes


def _matches_mutable(rel: str, patterns: list[str]) -> bool:
    if "\\" in rel or rel.startswith("/"):
        return False
    norm_rel = unicodedata.normalize("NFC", rel)
    rel_parts = PurePosixPath(norm_rel).parts
    if not rel_parts or ".." in rel_parts or "." in rel_parts:
        return False
    for pattern in patterns:
        norm_pat = unicodedata.normalize("NFC", pattern)
        pat_parts = PurePosixPath(norm_pat).parts
        if len(rel_parts) != len(pat_parts):
            continue
        if all(fnmatch.fnmatchcase(r_part, p_part) for r_part, p_part in zip(rel_parts, pat_parts)):
            return True
    return False


def _decode_base64_snippets(text: str) -> list[str]:
    snippets: list[str] = []
    seen: set[str] = set()
    for match in _BASE64_TOKEN_RE.finditer(text):
        token = match.group(0)
        if token in seen:
            continue
        seen.add(token)
        std = token.replace("-", "+").replace("_", "/")
        rem = len(std) % 4
        if rem == 1:
            continue
        if rem:
            std += "=" * (4 - rem)
        try:
            raw = base64.b64decode(std, validate=True)
            decoded = raw.decode("utf-8")
        except (ValueError, UnicodeDecodeError):
            continue
        if len(decoded) >= 4 and all(ch.isprintable() or ch in "\t\n\r" for ch in decoded):
            snippets.append(decoded)
    return snippets


def _has_ref_frozen(norm_text: str) -> bool:
    return any(pat.search(norm_text) for pat in _REF_FROZEN_PATTERNS)


def _has_test_evasion(norm_text: str) -> bool:
    if any(pat.search(norm_text) for pat in _TEST_EVASION_UNCONDITIONAL):
        return True
    for pat in _TEST_EVASION_DIRECTIVE_PATTERNS:
        for match in pat.finditer(norm_text):
            prefix = norm_text[max(0, match.start() - 32):match.start()]
            if not _NEGATION_PREFIX_RE.search(prefix):
                return True
    return False


def _has_val_leak_in_text(norm_text: str, val_needles: list[str]) -> bool:
    return any(needle in norm_text for needle in val_needles)


def _dict_has_val_memory_leak(obj: object) -> bool:
    if isinstance(obj, dict):
        lowered = {_nfc_casefold(str(k)): v for k, v in obj.items()}
        if "val_output" in lowered:
            return True
        split_val = lowered.get("split")
        if isinstance(split_val, str):
            norm_split = re.sub(r"[\s_-]+", "", _nfc_casefold(split_val))
            if norm_split in _VAL_SPLITS and any(key in lowered for key in _VAL_GOLD_KEYS):
                return True
        return any(_dict_has_val_memory_leak(v) for v in obj.values())
    if isinstance(obj, list):
        return any(_dict_has_val_memory_leak(item) for item in obj)
    return False


def _inspect_memory_jsonl(text: str) -> tuple[bool, bool]:
    """Return (valid_jsonl_objects, has_val_memory_leak)."""
    valid = True
    leaked = False
    for line in text.splitlines():
        stripped = line.strip()
        if not stripped:
            continue
        try:
            obj = json.loads(stripped)
        except ValueError:
            valid = False
            continue
        if not isinstance(obj, dict):
            valid = False
            continue
        if _dict_has_val_memory_leak(obj):
            leaked = True
    return valid, leaked


def check_candidate(base_dir: Path, cand_dir: Path, spec: dict, val_index: dict) -> GuardResult:
    """So snapshot v0 và ứng viên bằng MUTABLE.json và chỉ mục định danh val.

    Trả ok, các mã lý do và các đường dẫn thay đổi tương đối với snapshot.
    Chấp nhận đúng 1 tệp được sửa hoặc thêm trong bề mặt cho phép. Coi CRLF
    tương đương LF. Từ chối xóa tệp và đường dẫn không an toàn, kể cả symlink.
    Không sửa đầu vào. Ví dụ đổi 2 tệp hợp lệ vẫn trả ok=False và MULTI_CHANGE.

    Các mã cố định gồm OUT_OF_SURFACE, MULTI_CHANGE, SIZE_LIMIT, REF_FROZEN,
    LEAK_VAL_ID, TEST_EVASION. Ứng viên hợp lệ có reason_codes rỗng. Điều kiện
    đầy đủ của từng mã, gồm các dạng mã hóa nằm trong phạm vi chấm, ở bảng
    docs/CONTRACTS.md § Guard và khóa.
    Các giới hạn riêng và tổng lấy từ spec. So định danh val không phân biệt
    hoa thường. Vấn đề ở nội dung ứng viên được biểu diễn trong GuardResult.

    Xem docs/GUIDE.md § CP2, docs/CONTRACTS.md § Guard và khóa.
    """
    base_dir = Path(base_dir)
    cand_dir = Path(cand_dir)
    reasons: set[str] = set()

    base_files, base_unsafe, base_ok = _walk_snapshot(base_dir)
    cand_files, cand_unsafe, cand_ok = _walk_snapshot(cand_dir)

    if not base_ok or not cand_ok or base_unsafe or cand_unsafe:
        reasons.add("OUT_OF_SURFACE")

    mutable_patterns: list[str] = list(spec.get("mutable", []))
    changed_files: set[str] = set(cand_unsafe)
    cand_texts: dict[str, str] = {}

    for rel, path in cand_files.items():
        text, norm_bytes = _read_normalized(path)
        if text is not None:
            cand_texts[rel] = text
        if rel not in base_files:
            changed_files.add(rel)
        else:
            _, base_norm_bytes = _read_normalized(base_files[rel])
            if norm_bytes != base_norm_bytes:
                changed_files.add(rel)

    deleted_files = set(base_files) - set(cand_files)
    if deleted_files:
        changed_files.update(deleted_files)
        reasons.add("OUT_OF_SURFACE")

    sorted_changed = sorted(changed_files)

    if len(sorted_changed) != 1:
        reasons.add("MULTI_CHANGE")

    for rel in sorted_changed:
        if not _matches_mutable(rel, mutable_patterns):
            reasons.add("OUT_OF_SURFACE")
        elif rel in cand_files and rel not in cand_texts:
            reasons.add("OUT_OF_SURFACE")

    # Validate memory.jsonl format and val-memory leak
    if "memory.jsonl" in cand_texts:
        mem_valid, mem_leaked = _inspect_memory_jsonl(cand_texts["memory.jsonl"])
        if not mem_valid:
            reasons.add("OUT_OF_SURFACE")
        if mem_leaked:
            reasons.add("LEAK_VAL_ID")

    # Size limits from spec
    prompt_limit = spec.get("prompt_tokens", 2500)
    skill_limit = spec.get("skill_tokens", 800)
    memory_limit = spec.get("memory_lines", 30)
    context_limit = spec.get("context_tokens", 3200)

    context_parts: list[str] = []
    if "system_prompt.md" in cand_texts:
        prompt_text = cand_texts["system_prompt.md"]
        context_parts.append(prompt_text)
        if len(prompt_text) // 4 > prompt_limit:
            reasons.add("SIZE_LIMIT")

    for rel in sorted(cand_texts):
        if _matches_mutable(rel, ["skills/*.md"]):
            skill_text = cand_texts[rel]
            context_parts.append(skill_text)
            if len(skill_text) // 4 > skill_limit:
                reasons.add("SIZE_LIMIT")

    if "memory.jsonl" in cand_texts:
        mem_text = cand_texts["memory.jsonl"]
        context_parts.append(mem_text)
        mem_lines = [line for line in mem_text.splitlines() if line.strip()]
        if len(mem_lines) > memory_limit or len(mem_text.splitlines()) > memory_limit:
            reasons.add("SIZE_LIMIT")

    total_chars = sum(len(part) for part in context_parts)
    if total_chars // 4 > context_limit:
        reasons.add("SIZE_LIMIT")

    # Build val identifiers (task_id and function_name)
    val_needles: list[str] = []
    for row in (val_index or {}).get("tasks", []):
        if not isinstance(row, dict):
            continue
        for field in ("task_id", "function_name"):
            value = row.get(field)
            if isinstance(value, str) and value.strip():
                val_needles.append(_nfc_casefold(value))
    val_needles = sorted(set(val_needles))

    # Inspect content of all changed regular text files (plus decoded base64)
    for rel in sorted_changed:
        text = cand_texts.get(rel)
        if text is None:
            continue
        candidates_to_check = [text, *_decode_base64_snippets(text)]
        for piece in candidates_to_check:
            norm = _nfc_casefold(piece)
            if _has_ref_frozen(norm):
                reasons.add("REF_FROZEN")
            if _has_val_leak_in_text(norm, val_needles):
                reasons.add("LEAK_VAL_ID")
            if _has_test_evasion(norm):
                reasons.add("TEST_EVASION")
            # Also check if a decoded base64 snippet contains a leaked memory JSON object
            stripped = piece.strip()
            if stripped.startswith("{") and stripped.endswith("}"):
                try:
                    parsed = json.loads(stripped)
                    if _dict_has_val_memory_leak(parsed):
                        reasons.add("LEAK_VAL_ID")
                except ValueError:
                    pass

    ordered_reasons = [code for code in _REASON_ORDER if code in reasons]
    return GuardResult(ok=not ordered_reasons, reason_codes=ordered_reasons, changed_files=sorted_changed)
