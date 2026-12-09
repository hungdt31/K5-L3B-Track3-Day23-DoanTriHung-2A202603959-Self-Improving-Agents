# Báo cáo quyết định

## Điều kiện đo

| Mục | Ghi nhận |
|---|---|
| Mode và model thực dùng | `mock` · `qwen/qwen3-coder-30b-a3b-instruct` (tổng 104 lượt gọi ghi trong `results/llm_usage.jsonl`, đã xuất 104 tệp cache trong `results/llm_cache/`, chi phí 0 USD). |
| Lý do chọn ngưỡng trước val | Chốt ngưỡng theo khoảng cho phép trước khi tạo ứng viên: `min_net_gain=4` (tăng ròng ≥ +10 pp trên 40 cặp để tránh nhiễu), `max_broken=2` (khống chế hồi quy tối đa 2 bài), `max_protected_broken=0` và `max_critical=0` (bắt buộc không hỏng bài bảo vệ hay lỗi nghiêm trọng), `max_token_increase_pct=20` (tránh nhồi context), `require_significance=false` với `alpha=0.10` (luôn báo cáo p-value và CI 90% vì cỡ mẫu n=40 dễ thiếu lực kiểm định), `smoke_required=3` (bắt buộc 3/3 smoke trước khi đổi ACTIVE). |
| Có dùng ứng viên mẫu hoặc sửa tay không | Không (`used_example: false`, `edited_by_human: false`). Ứng viên `v1` do `starter/propose.py` sinh từ `submission/idea.json` dựa hoàn toàn trên bằng chứng `dev`. |

## Bảng từ bằng chứng

Chạy `python run.py report-tables` để sinh bảng sau. Không sửa tay.

<!-- tables:auto -->
| Chỉ số | Kết quả |
|---|---|
| Ứng viên | v1 |
| Tệp thay đổi | system_prompt.md |
| SHA-256 cấu hình v0 | 964ede15b100d6215f1234a16d2165c93deacaf6119de153417ed8f2e63e973c |
| SHA-256 cấu hình ứng viên | 3ecbd8fa3e851c3b1d86a539345c84a6aa2195a0bf2f7fd9ff10ea7e02cfecf9 |
| Cụm dev | chunk:edge_empty (3), dedupe:edge_order (3), moving_average:edge_window (3) |
| Dự đoán Δpass | 20.0 pp |
| Dự đoán Δtoken | 12.0 % |
| Cùng đạt / cải thiện b / hồi quy c / cùng trượt | 17 / 9 / 3 / 11 |
| Hồi quy protected | 1 |
| Δpass | 15,00 pp |
| McNemar exact p | 0,1460 |
| Khoảng tin cậy 90 % | 0,00 đến 30,00 pp |
| Δtoken | 15,47 % |
| Quyết định | REJECT |
| Rollback | v0, smoke 3/3 |
<!-- /tables:auto -->

## Lập luận

| Mục | Phân tích |
|---|---|
| Mỗi câu thêm vào dựa trên bằng chứng dev nào (task_id, bạn thấy gì) | Ba câu nối vào cuối `system_prompt.md` đều bám trực tiếp yêu cầu trong `tasks/dev/*/issue.md` và 3 cụm lỗi ở `results/runs/v0-dev.jsonl` (cả 9 bài đều qua `visible` nhưng trượt `evaluator`): (1) *"For chunking, keep the final partial batch and reject empty input or nonpositive size."* từ cụm `chunk:edge_empty` (`dev-chunk-50ce085b3a`, `dev-chunk-5a0b7d48d0`, `dev-chunk-f227677edf`), nơi mã gốc cắt thiếu batch cuối và bỏ sót kiểm tra đầu vào rỗng / `size <= 0`. (2) *"For deduplication, preserve first-encounter order, accept list items with reverse, and drop the ignored sentinel."* từ cụm `dedupe:edge_order` (`dev-dedupe-0ca8583033`, `dev-dedupe-8b4a15e2ea`, `dev-dedupe-d3da4beb4a`), nơi mã gốc dùng `sorted(set(items))` làm mất thứ tự xuất hiện và hỏng với phần tử kiểu `list`. (3) *"For moving averages, reject nonpositive or overlong windows including empty input."* từ cụm `moving_average:edge_window` (`dev-moving-average-67f4d2b7bd`, `dev-moving-average-e03ee8f35c`, `dev-moving-average-fb26dc304b`), nơi mã gốc thiếu kiểm tra `window <= 0` và `window > len(items)` kể cả đầu vào rỗng. |
| Quyết định là gì, mỗi lý do ứng với ngưỡng nào | Quyết định: **`REJECT`** (`exit_code = 1`), giữ `versions/ACTIVE` ở `v0` (không chạy `release`). Hai ngưỡng bị vi phạm trong `PREREG.json`: (1) `c = 3 > max_broken (2)` — số bài bị làm hỏng vượt ngưỡng tối đa 2; (2) `c_protected = 1 > max_protected_broken (0)` — làm hỏng 1 bài bảo vệ (`val-paginate-0e8af1df35`). Các ngưỡng còn lại đều đạt: tăng ròng `b - c = 6 >= min_net_gain (4)`, `critical = 0 <= max_critical (0)`, `Δtoken = +15,47% <= max_token_increase_pct (20%)`; `require_significance = false` nên không chặn theo `alpha = 0,10` (nhưng vẫn báo cáo `p = 0,1460` và CI 90% `[0,00; 30,00] pp`). |
| Δpass và Δtoken: dự đoán so với đo thật | `Δpass`: dự đoán `+20,0 pp`, đo thật `+15,00 pp` (thấp hơn dự đoán `5,00 pp`; có `b = 9` bài cải thiện nhưng bị kéo giảm bởi `c = 3` bài hồi quy ở các họ không nhắm tới). `Δtoken`: dự đoán `+12,0%`, đo thật `+15,47%` (`466,55` → `538,725` token/tác vụ, cao hơn dự đoán `3,47 điểm %` do thêm 3 câu dài vào prompt làm tăng cả số token prompt trung bình, nhưng vẫn nằm trong trần `20%`). |
| Bài nào đổi đạt/trượt, thuộc nhóm lỗi nào. Nêu ít nhất một bài bị làm hỏng (c), nếu không có ghi c = 0 | Tổng cộng 12 bài đổi kết quả (`b = 9`, `c = 3`, `n11 = 17`, `n00 = 11`): **Cải thiện (`b = 9`):** `chunk` có 4 bài đều sửa được `edge_empty` (`val-chunk-0cb759c88b`, `val-chunk-3877a78313`, `val-chunk-89d0ae5397` [protected], `val-chunk-aca6163b3d`); các họ còn lại mỗi họ cải thiện 1 bài gồm `merge_config` (`val-merge-config-ab1d9cd77f`, `edge_none`), `normalize_name` (`val-normalize-name-9e8f1ddaab`, `edge_unicode`), `paginate` (`val-paginate-2f5a39369a`, `edge_bounds`), `parse_ts` (`val-parse-ts-8ddd7cdd5c`, `edge_tz`), `round_money` (`val-round-money-a9c0827bec`, `edge_rounding`). **Bị làm hỏng (`c = 3`):** (1) `val-paginate-0e8af1df35` (họ `paginate`, **protected**, đổi từ đạt sang trượt `edge_bounds` — trực tiếp kích hoạt chặn `max_protected_broken = 0`); (2) `val-merge-config-70676c0963` (họ `merge_config`, trượt `edge_none`); (3) `val-normalize-name-c8e7363539` (họ `normalize_name`, trượt `edge_unicode`). |
| Val còn hạn chế gì (ít mẫu, thiên lệch khi chọn ứng viên) | Thứ nhất, cỡ mẫu `n = 40` (chỉ có 8 bài `protected` và vài bài mỗi họ) còn nhỏ nên sai số lấy mẫu lớn: dù `Δpass = +15,00 pp`, khoảng tin cậy bootstrap 90% trải rộng `[0,00; 30,00] pp` (chạm 0) và kiểm định McNemar exact cho `p = 0,1460 > 0,10`, chưa đủ bằng chứng thống kê mạnh. Thứ hai, rủi ro thiên lệch chọn lọc (selection bias / winner's curse): nếu dùng `val` để lặp nhiều lần chọn ứng viên hoặc nới ngưỡng sau khi thấy kết quả thì hiệu năng trên `val` bị đánh giá quá lạc quan và mất tính độc lập. Thứ ba, kết quả này đo ở mode `mock` (tất định theo quy tắc), cần đo lại khi áp dụng trên LLM thực có dao động sinh mã. |
| Held-out so với val, chưa có thì ghi CHƯA ĐO | **CHƯA ĐO** (tập held-out do giảng viên chấm độc lập sau bước `freeze` trên cả `v0` và ứng viên `v1` đã khóa, dù `ACTIVE` vẫn là `v0`). |
| Bước tiếp theo và cách kiểm chứng | Vì kết quả là `REJECT`, giữ nguyên `ACTIVE = v0` và không sửa lại ứng viên hay `PREREG.json` trên workspace này. Hướng cải tiến ở vòng tiếp theo trên một workspace/kỳ đánh giá mới: (1) thu hẹp thay đổi chỉ tập trung vào **một cụm lỗi duy nhất** có hiệu quả sạch (ưu tiên `chunk:edge_empty`, vì trên `val` cụm này cải thiện `4/0` không gây hồi quy) thay vì nhồi đồng thời chỉ dẫn cho 3 họ trong một câu sửa dễ gây nhiễu sang `paginate`/`merge_config`/`normalize_name`; (2) cân nhắc thêm một tệp ngắn trong `skills/*.md` tách biệt theo họ để giảm tác dụng phụ và tiết kiệm token; (3) lặp lại đúng quy trình an toàn: khóa `PREREG` trước, kiểm `guard`, khóa ứng viên trước khi chạy đánh giá ghép cặp trên `val` và xác nhận thêm trên tập độc lập (`val_b` / held-out) để tránh chọn nhầm theo nhiễu, chỉ `release --approve` khi đạt đủ `c <= 2`, `c_protected = 0` và smoke `3/3`. |
