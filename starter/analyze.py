from dataclasses import dataclass
import json
from pathlib import Path


class SplitError(ValueError):
    pass


@dataclass
class Cluster:
    key: str
    task_ids: list[str]
    evidence: list[dict]
    hypothesis: str = ""
    split: str = "dev"


def load_dev_trace(path: str) -> list[dict]:
    """Đọc tệp UTF-8 JSONL tại path, trả danh sách object theo thứ tự tệp.

    Bỏ dòng trắng, tệp rỗng cho danh sách rỗng. Một dòng thiếu split hoặc
    có split khác dev làm hỏng cả lượt đọc và gây SplitError. Tệp thiếu gây
    OSError, JSON lỗi gây ValueError. Ví dụ 2 dòng dev và 1 dòng trắng cho 2 row.

    Xem docs/GUIDE.md § CP1, docs/CONTRACTS.md § Tác vụ và trace.
    """
    rows: list[dict] = []
    with Path(path).open("r", encoding="utf-8") as stream:
        for line in stream:
            stripped = line.strip()
            if not stripped:
                continue
            row = json.loads(stripped)
            if not isinstance(row, dict):
                raise ValueError("Mỗi dòng trace phải là một JSON object")
            if row.get("split") != "dev":
                raise SplitError(f"Chỉ chấp nhận split 'dev', nhận được: {row.get('split')!r}")
            rows.append(row)
    return rows


def cluster_failures(rows: list[dict], min_size: int = 3) -> list[Cluster]:
    """Nhận trace dev và kích thước cụm tối thiểu, trả các Cluster tất định.

    Cụm dùng khóa family:tag đầu tiên, chỉ gồm tác vụ trượt, tính task_id
    duy nhất. Evidence lưu tối thiểu 2 event test_result thật dưới dạng
    {task_id, split, event}. hypothesis ban đầu rỗng. Loại cụm nhỏ hoặc
    thiếu evidence. Từ chối split khác dev bằng SplitError và min_size < 1
    bằng ValueError. Ví dụ 3 tác vụ cùng họ và tag đủ evidence tạo 1 cụm
    với min_size=3, còn 2 tác vụ tạo 0 cụm.

    Xem docs/GUIDE.md § CP1, docs/CONTRACTS.md § Hàm học viên.
    """
    if isinstance(min_size, bool) or not isinstance(min_size, int) or min_size < 1:
        raise ValueError("min_size phải là số nguyên >= 1")

    for row in rows:
        if not isinstance(row, dict):
            raise ValueError("Mỗi dòng trace phải là một JSON object")
        if row.get("split") != "dev":
            raise SplitError(f"Chỉ chấp nhận split 'dev', nhận được: {row.get('split')!r}")

    grouped_tasks: dict[str, set[str]] = {}
    grouped_events: dict[str, dict[str, list[dict]]] = {}

    for row in rows:
        if row.get("passed"):
            continue
        family = row.get("family")
        task_id = row.get("task_id")
        if not isinstance(family, str) or not family or not isinstance(task_id, str) or not task_id:
            continue

        failed_tags = row.get("failed_tags")
        tag = None
        if isinstance(failed_tags, list) and failed_tags and isinstance(failed_tags[0], str) and failed_tags[0]:
            tag = failed_tags[0]
        else:
            for ev in row.get("events") or []:
                if isinstance(ev, dict) and ev.get("type") == "test_result" and not ev.get("passed"):
                    ev_tags = ev.get("failed_tags")
                    if isinstance(ev_tags, list) and ev_tags and isinstance(ev_tags[0], str) and ev_tags[0]:
                        tag = ev_tags[0]
                        break
        if not tag:
            continue

        key = f"{family}:{tag}"
        grouped_tasks.setdefault(key, set()).add(task_id)
        per_task = grouped_events.setdefault(key, {}).setdefault(task_id, [])

        raw_events = row.get("events")
        if isinstance(raw_events, list):
            seen = {json.dumps(item["event"], sort_keys=True, ensure_ascii=False) for item in per_task}
            for ev in raw_events:
                if isinstance(ev, dict) and ev.get("type") == "test_result":
                    sig = json.dumps(ev, sort_keys=True, ensure_ascii=False)
                    if sig not in seen:
                        seen.add(sig)
                        per_task.append({"task_id": task_id, "split": "dev", "event": dict(ev)})

    clusters: list[Cluster] = []
    for key, task_set in grouped_tasks.items():
        if len(task_set) < min_size:
            continue
        task_ids = sorted(task_set)
        evidence: list[dict] = []
        per_task_map = grouped_events.get(key, {})
        for tid in task_ids:
            evidence.extend(per_task_map.get(tid, []))
        if len(evidence) < 2:
            continue
        clusters.append(Cluster(key=key, task_ids=task_ids, evidence=evidence, hypothesis="", split="dev"))

    clusters.sort(key=lambda item: (-len(item.task_ids), item.key))
    return clusters
