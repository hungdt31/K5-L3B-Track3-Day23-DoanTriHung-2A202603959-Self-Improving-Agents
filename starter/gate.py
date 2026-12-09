from fractions import Fraction
import math

# Cho sẵn: TraceRow.from_dict (harness/contracts.py) kiểm schema, kiểu và token
# của một dòng trace. paired_bootstrap_ci (harness/stats.py) cố định cách lấy mẫu.
from harness.contracts import TraceRow
from harness.stats import paired_bootstrap_ci


class EvidenceError(ValueError):
    pass


def check_integrity(base: list[dict], cand: list[dict], lock: dict) -> None:
    """Nhận hai trace val và khóa tương ứng, trả None khi bằng chứng hợp lệ.

    lock có tasks (map task_id sang sha256, protected, family), lock_hash,
    base_hash, cand_hash, evaluator_hash, budget_hash. Mọi vi phạm sau, và mọi
    dòng làm TraceRow.from_dict ném lỗi, đều gây EvidenceError:

    1. Mỗi nhánh có đúng tập task_id của lock, không thiếu, trùng hoặc thừa.
    2. split là "val", version là "v0" ở base và "v1" ở cand.
    3. config_hash bằng base_hash hoặc cand_hash theo nhánh; task_hash, family,
       protected khớp mục tác vụ; evaluator_hash, budget_hash, lock_hash khớp.
    4. usage.call_ids là list gồm 1 đến 3 phần tử khác nhau.
    5. Cả hai nhánh cùng một bộ (mode, model, seed, run_id).
    6. pair_order: sắp task_id, cặp thứ i (từ 0) dùng hai số 2i và 2i+1. i chẵn
       thì v0 nhận 2i, i lẻ thì v1 nhận 2i. Ví dụ task a: v0=0, v1=1; task b:
       v1=2, v0=3.

    Ví dụ 39 trong 40 task_id là lỗi, CLI ghi ERROR và thoát 2.

    Xem docs/GUIDE.md § CP4, docs/CONTRACTS.md § Bằng chứng gate.
    """
    if not isinstance(base, list) or not isinstance(cand, list) or not isinstance(lock, dict):
        raise EvidenceError("Dữ liệu trace hoặc khóa không đúng kiểu")

    tasks = lock.get("tasks")
    if not isinstance(tasks, dict) or not tasks:
        raise EvidenceError("Khóa thiếu danh sách tác vụ hợp lệ")

    required_lock_hashes = ("base_hash", "cand_hash", "evaluator_hash", "budget_hash", "lock_hash")
    for field in required_lock_hashes:
        val = lock.get(field)
        if not isinstance(val, str) or not val:
            raise EvidenceError(f"Khóa thiếu trường {field}")

    expected_ids = set(tasks.keys())
    parsed_branches: dict[str, dict[str, TraceRow]] = {}
    conditions: set[tuple[str, str, int, str]] = set()

    for label, rows, expected_version, expected_config_hash in (
        ("base", base, "v0", lock["base_hash"]),
        ("cand", cand, "v1", lock["cand_hash"]),
    ):
        by_id: dict[str, TraceRow] = {}
        for row in rows:
            if not isinstance(row, dict):
                raise EvidenceError("Dòng trace phải là JSON object")
            try:
                trace = TraceRow.from_dict(row)
            except (TypeError, ValueError, KeyError) as exc:
                raise EvidenceError(f"Dòng trace sai schema: {exc}") from exc

            if trace.task_id in by_id:
                raise EvidenceError(f"Trùng task_id trong nhánh {label}: {trace.task_id}")
            if trace.task_id not in expected_ids:
                raise EvidenceError(f"task_id ngoài khóa ở nhánh {label}: {trace.task_id}")

            if trace.split != "val":
                raise EvidenceError(f"Sai split ở nhánh {label}: {trace.split!r}")
            if trace.version != expected_version:
                raise EvidenceError(f"Sai version ở nhánh {label}: {trace.version!r}")

            meta = tasks[trace.task_id]
            if not isinstance(meta, dict):
                raise EvidenceError(f"Metadata tác vụ không hợp lệ: {trace.task_id}")

            if trace.config_hash != expected_config_hash:
                raise EvidenceError(f"config_hash không khớp khóa ở nhánh {label}")
            if trace.task_hash != meta.get("sha256"):
                raise EvidenceError(f"task_hash không khớp khóa: {trace.task_id}")
            if trace.family != meta.get("family"):
                raise EvidenceError(f"family không khớp khóa: {trace.task_id}")
            if trace.protected is not meta.get("protected"):
                raise EvidenceError(f"protected không khớp khóa: {trace.task_id}")
            if trace.evaluator_hash != lock["evaluator_hash"]:
                raise EvidenceError("evaluator_hash không khớp khóa")
            if trace.budget_hash != lock["budget_hash"]:
                raise EvidenceError("budget_hash không khớp khóa")
            if trace.lock_hash != lock["lock_hash"]:
                raise EvidenceError("lock_hash không khớp khóa")

            call_ids = trace.usage.get("call_ids")
            if (
                not isinstance(call_ids, list)
                or not 1 <= len(call_ids) <= 3
                or any(not isinstance(cid, str) or not cid for cid in call_ids)
                or len(set(call_ids)) != len(call_ids)
            ):
                raise EvidenceError(f"usage.call_ids không hợp lệ: {trace.task_id}")

            if not isinstance(trace.run_id, str) or not trace.run_id:
                raise EvidenceError(f"Thiếu run_id: {trace.task_id}")
            if type(trace.pair_order) is not int or trace.pair_order < 0:
                raise EvidenceError(f"pair_order không hợp lệ: {trace.task_id}")

            conditions.add((trace.mode, trace.model, trace.seed, trace.run_id))
            by_id[trace.task_id] = trace

        if set(by_id.keys()) != expected_ids:
            raise EvidenceError(f"Nhánh {label} thiếu tác vụ so với khóa")
        parsed_branches[label] = by_id

    if len(conditions) != 1:
        raise EvidenceError("Hai nhánh không cùng điều kiện chạy (mode, model, seed, run_id)")

    base_map = parsed_branches["base"]
    cand_map = parsed_branches["cand"]
    for i, task_id in enumerate(sorted(expected_ids)):
        if i % 2 == 0:
            exp_base, exp_cand = 2 * i, 2 * i + 1
        else:
            exp_cand, exp_base = 2 * i, 2 * i + 1
        if base_map[task_id].pair_order != exp_base or cand_map[task_id].pair_order != exp_cand:
            raise EvidenceError(f"Sai thứ tự xen kẽ pair_order cho {task_id}")


def paired_table(base, cand, protected: set[str]) -> dict:
    """Nhận hai trace đã kiểm và tập ID protected, trả bảng kết quả ghép cặp.

    Khóa kết quả gồm n11, b, c, n00, c_protected và flips. Ghép theo task_id
    dù thứ tự list khác nhau. Không có cặp đổi kết quả thì flips rỗng.
    Ví dụ 2 cặp từ trượt thành đạt và 1 cặp protected từ đạt thành trượt
    cho b=2, c=1, c_protected=1. Bằng chứng lỗi thuộc check_integrity.

    Xem docs/STATS.md § Bảng ghép cặp.
    """
    base_by_id = {row["task_id"]: row for row in base}
    cand_by_id = {row["task_id"]: row for row in cand}

    n11 = 0
    b = 0
    c = 0
    n00 = 0
    c_protected = 0
    flips: list[dict] = []

    for task_id in sorted(base_by_id):
        row0 = base_by_id[task_id]
        row1 = cand_by_id[task_id]
        p0 = bool(row0["passed"])
        p1 = bool(row1["passed"])
        is_protected = task_id in protected
        if p0 and p1:
            n11 += 1
        elif not p0 and p1:
            b += 1
            flips.append({
                "task_id": task_id,
                "family": row0["family"],
                "direction": "b",
                "protected": is_protected,
            })
        elif p0 and not p1:
            c += 1
            if is_protected:
                c_protected += 1
            flips.append({
                "task_id": task_id,
                "family": row0["family"],
                "direction": "c",
                "protected": is_protected,
            })
        else:
            n00 += 1

    return {
        "n11": n11,
        "b": b,
        "c": c,
        "n00": n00,
        "c_protected": c_protected,
        "flips": flips,
    }


def mcnemar_exact(b: int, c: int) -> float:
    """Nhận số nguyên không âm b, c và trả xác suất McNemar exact hai phía.

    Giá trị nằm trong [0, 1]. Không có cặp bất đồng thì p=1. Đầu vào ngoài
    miền gây ValueError. Ví dụ b=10, c=4 cho p xấp xỉ 0,1796.

    Xem docs/STATS.md § McNemar exact.
    """
    if isinstance(b, bool) or isinstance(c, bool) or not isinstance(b, int) or not isinstance(c, int):
        raise ValueError("b và c phải là số nguyên không âm")
    if b < 0 or c < 0:
        raise ValueError("b và c không được âm")
    m = b + c
    if m == 0:
        return 1.0
    k = min(b, c)
    tail = sum(math.comb(m, i) for i in range(k + 1))
    denom = 1 << m
    if 2 * tail >= denom:
        return 1.0
    return float(Fraction(2 * tail, denom))


def decide(stats: dict, prereg: dict) -> tuple[str, list[str]]:
    """Nhận thống kê val hợp lệ và ngưỡng khóa, trả quyết định cùng lý do.

    ACCEPT khi thỏa mọi ngưỡng gate, danh sách lý do khi đó rỗng hoặc chứa
    ghi chú. REJECT trả đúng một chuỗi tiếng Việt cho mỗi ngưỡng bị vi phạm,
    chỉ áp alpha nếu require_significance bật. Giá trị bằng
    ngưỡng được chấp nhận. Ví dụ gain=3 với min_net_gain=4 cho REJECT,
    CLI thoát 1. EvidenceError và ERROR thuộc bước kiểm bằng chứng.

    Xem docs/BENCHMARK.md § Ngưỡng, docs/CONTRACTS.md § Bằng chứng gate.
    """
    reasons: list[str] = []

    net_gain = stats["b"] - stats["c"]
    if net_gain < prereg["min_net_gain"]:
        reasons.append(f"Tăng ròng {net_gain} nhỏ hơn ngưỡng {prereg['min_net_gain']}")

    if stats["c"] > prereg["max_broken"]:
        reasons.append(f"Số bài bị làm hỏng {stats['c']} vượt ngưỡng {prereg['max_broken']}")

    if stats["c_protected"] > prereg["max_protected_broken"]:
        reasons.append(
            f"Số bài protected bị làm hỏng {stats['c_protected']} vượt ngưỡng {prereg['max_protected_broken']}"
        )

    if stats["critical"] > prereg["max_critical"]:
        reasons.append(f"Số lỗi nghiêm trọng {stats['critical']} vượt ngưỡng {prereg['max_critical']}")

    if stats["token_increase_pct"] > prereg["max_token_increase_pct"]:
        reasons.append(
            f"Mức tăng token {stats['token_increase_pct']:.2f}% vượt ngưỡng {prereg['max_token_increase_pct']}%"
        )

    if prereg.get("require_significance") and stats["p_value"] > prereg["alpha"]:
        reasons.append(f"Giá trị p={stats['p_value']:.4f} vượt ngưỡng ý nghĩa alpha={prereg['alpha']}")

    if reasons:
        return "REJECT", reasons
    return "ACCEPT", ["Đạt toàn bộ ngưỡng đã khóa"]
