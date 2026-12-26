# Garmin × Coach Dyno: thiết kế lại

Trạng thái: **đã duyệt, đang làm giai đoạn 1** · Issue: ISS-032 · 2026-12-26 · Thay phần Garmin trong
[garmin-coach-planning](garmin-coach-planning.md), nối tiếp [dynamic-race-coach](dynamic-race-coach.md).

## 1. Kết luận

Garmin là nơi vận động viên (VĐV) đang sống: đồng hồ đeo 24/7, giáo án 16 tuần, lịch, giải đua và
3.611 hoạt động đều ở đó. Coach Dyno hiện chỉ lấy vài con số mỗi sáng, một phần bị sai, rồi tự nghĩ ra
một lịch khác. Thiết kế mới đảo lại:

1. **Garmin là nguồn sự thật** cho giáo án, lịch và sức khỏe. **Runalyze là phòng phân tích** (mục 5).
2. **Dyno là bộ não huấn luyện**: hiểu hoàn cảnh, giải thích, điều chỉnh. Không tranh lịch với Garmin.
3. **Telegram là nơi trò chuyện**: nói bình thường là đủ, nút bấm chỉ để xác nhận nhanh.
4. **Dyno ghi ngược được lên đồng hồ**: tạo bài, đặt lịch. Có xem trước, xác nhận, hoàn tác.

## 2. VĐV thật sự cần gì

| Lúc | Câu hỏi thật | Dyno cần biết |
|---|---|---|
| Sáng dậy | "Hôm nay tập gì, có nên tập không?" | Bài hôm nay trong giáo án, giấc ngủ vừa xong, HRV so với nền |
| Trước bài | "Chạy thế nào cho đúng?" | Các bước của bài, zone, thời tiết |
| Chạy xong | "Vậy có tốt không?" | Bài dự định so với bài thật, từng lap, thời gian trong zone |
| Khi đời chen vào | "Mai bận, dời được không?" | Cả tuần, bài nào quan trọng, bài nào bỏ được |
| Cuối tuần | "Mình có đang tiến bộ không?" | Xu hướng nhiều tuần, so với chính mình trước đây |
| Gần giải | "Mục tiêu nào hợp lý?" | Kết quả thật, bài dài, dự báo, độ tươi |

Nguyên tắc: trả lời câu hỏi trước, số liệu chỉ để chứng minh. Mỗi tin tối đa ba con số quan trọng.

## 3. Hiện trạng đã kiểm chứng

Đo trên tài khoản thật ngày 2026-12-26, chỉ gọi hàm đọc.

| Vấn đề | Bằng chứng | Hậu quả |
|---|---|---|
| Không đọc giáo án | Garmin có giáo án Marathon 16 tuần (28/09–17/01); app không gọi | App xếp 7 km nhẹ ngày 27/12, giáo án ghi 90' Z2 + 60' Z3 |
| Đọc sai tên trường | Sleep Score, HRV đêm qua, stress, Training Status trống cả 30 ngày | Coach thiếu tín hiệu hồi phục |
| Sai ý nghĩa | "Body Battery sáng" thực ra là lượng pin **sạc được** | Lời khuyên dựa trên số sai |
| Nuốt lỗi | `_safe()` biến mọi lỗi thành `None` | Hỏng nhiều tháng không ai biết |
| Sai giờ | Briefing 05:00; đồng bộ 05:45; giấc ngủ kết thúc 05:30 | Tin sáng không có đêm vừa rồi |
| Mất lịch sử | App không có bài nào từ 27/06 đến 07/11; Garmin có 68 bài, 519 km | Coach không biết cả mùa hè tập gì |
| Ngưỡng lệch | Garmin: LTHR 164, FTP 310 W. Config: 168, 315 W | Zone lệch |

## 4. Bản đồ dữ liệu Garmin

✅ đã gọi và có dữ liệu · ⚪ gọi được nhưng trống hoặc thưa · 🔲 thư viện có, chưa thử

| Nhóm | Dữ liệu | | Dyno dùng để |
|---|---|---|---|
| **Giáo án & lịch** | Giáo án, lịch tháng, giải đua, ghi chú | ✅ | Lịch gốc, đếm ngược đúng giải |
| | Chi tiết bài: khởi động, số lần lặp, zone, thời lượng | ✅ | Giải thích bài, so với bài thật |
| | Thư viện bài đã lưu | ✅ | Dùng lại bài quen |
| **Hoạt động** | 3.611 hoạt động (kể cả đi bộ), tóm tắt | ✅ | Lịch sử nhiều năm, so với chính mình |
| | Lap, thời gian trong từng HR zone, stream chi tiết, thời tiết, giày | ✅ | Phân tích bài sâu hơn |
| | Thời gian trong từng power zone | ⚪ | Tính từ stream khi có power |
| | Sức mạnh, cardio, pilates (7 trong 60 hoạt động gần nhất) | ✅ | Tính vào tải và xếp xen kẽ |
| | Chi tiết set tập sức mạnh | 🔲 | Tập bổ trợ |
| **Hồi phục** | Readiness buổi sáng kèm từng yếu tố, thời gian hồi phục | ✅ | Quyết định trong ngày |
| | HRV đêm + dải nền, giấc ngủ, các pha ngủ, nhịp thở | ✅ | Xu hướng hồi phục |
| | Body Battery theo giờ và sự kiện, stress | ✅ | Chọn giờ tập, thấy ngày căng |
| | SpO2 | ⚪ | Chỉ dùng khi đủ dữ liệu |
| **Tải & thể lực** | Training Status, tải cấp/mạn, cân bằng tải, thích nghi nhiệt | ✅ | Kiểm soát khối lượng, chuẩn bị nóng ẩm |
| | VO2max, Endurance Score, Hill Score, LTHR, FTP | ✅ | Xu hướng, cập nhật zone |
| | Dự báo 5K/10K/HM/FM, kỷ lục cá nhân | ✅ | Bàn mục tiêu |
| | Running tolerance | ⚪ | Bỏ qua đến khi có dữ liệu |
| **Đời sống** | Cân nặng, bước chân, phút vận động, nhật ký lifestyle | ✅ | Bối cảnh, liên hệ với giấc ngủ |
| | Nước uống, dinh dưỡng | ⚪ | Chỉ dùng nếu VĐV bắt đầu ghi |
| **Ghi** | Tạo bài chạy, đặt lịch, gỡ lịch, xóa bài | 🔲 | Đưa bài của Dyno lên đồng hồ |
| | Đổi tên hoạt động, ghi cân nặng, nước uống | 🔲 | Để sau |

**Không dùng:** golf, chu kỳ kinh nguyệt, thai kỳ, huy hiệu, thử thách, pin mặt trời, FTP đạp xe.
**Chặn hẳn trong code:** xóa hoặc sửa hoạt động, xóa dữ liệu sức khỏe, GraphQL tự do, đăng xuất.

## 5. Triết lý huấn luyện

**Thứ tự ưu tiên khi các tín hiệu mâu thuẫn**

1. Đau, ốm, chấn thương: dừng bài nặng.
2. Lời VĐV: cảm giác, lịch sống, mong muốn.
3. Xu hướng: ít nhất hai tín hiệu hồi phục cùng xấu, hoặc kéo dài từ ba ngày.
4. Điểm số một ngày: chỉ là gợi ý. Readiness 53 không tự hủy một bài.

**Bài nào cũng có vai trò.** Mỗi bài được gắn: *bài khóa* (long run, threshold), *bài hỗ trợ* hoặc
*bài linh hoạt*. Khi bận, giữ bài khóa trước, bỏ bài linh hoạt, không dồn bài chạy bù.

**Điều chỉnh từ nhẹ đến mạnh:** giữ bài, giảm cường độ → rút ngắn → đổi ngày → đổi loại → nghỉ.
Dyno chọn mức nhẹ nhất giải quyết được vấn đề.

**Trung thực về mục tiêu.** Garmin dự báo FM 3:55, Runalyze 4:35, Techcombank 06/12 thực chạy khoảng 5:03.
Dyno nêu cả ba, ưu tiên kết quả thật và bài dài gần đây, rồi để VĐV chọn.

### Garmin hay Runalyze

Runalyze nhận dữ liệu từ chính Garmin. Vì vậy: **Garmin cho biết điều gì đã và sẽ diễn ra; Runalyze cho biết
điều đó có nghĩa gì về lâu dài.** Mỗi chỉ số có đúng một nguồn chính. Không trộn, không lấy trung bình.

Đối chiếu trên sáu ngày từ 17/12 đến 26/12:

| Chỉ số | Garmin | Runalyze | Kết luận |
|---|---|---|---|
| HRV, điểm ngủ | 48 ms, 77 | 48 ms, 77 | Trùng cả sáu ngày |
| Giờ ngủ, nhịp tim nghỉ | 345', 49 | 346', 50 | Lệch tối đa một đơn vị |
| ACWR ngày 20/12 | 1.4 | 0.6 | Khác công thức và giờ chốt: phải chọn một |
| VO2max | 51 | 37.7 | Hai thang đo khác nhau, không so được |
| Dự báo FM | 3:55 | 4:35 | Kỷ lục FM trong Runalyze là 4:29 |
| Cự ly, nhịp tim từng bài | 10.02 km, 147 | 10.02 km, 147 | Trùng |

| Nhu cầu | Nguồn chính | Dự phòng | Lý do |
|---|---|---|---|
| Giáo án, lịch, các bước bài, giải | **Garmin** | Lịch đã lưu trong app | Lịch bài và giải bên Runalyze đang trống |
| Tạo bài, đặt lịch lên đồng hồ | **Garmin** | Chỉ lưu trong app | Đồng hồ đọc từ Garmin |
| Giấc ngủ, HRV, nhịp tim nghỉ | **Garmin** | Runalyze | Nguồn gốc, có sớm hơn |
| Readiness, Body Battery, stress, thời gian hồi phục | **Garmin** | Không có | Chỉ Garmin có |
| Tải ngắn hạn: ACWR, Training Status, cân bằng tải | **Garmin** | ACWR của app, ghi rõ nguồn | Tính cả bài không phải chạy |
| So bài dự định với bài thật | **Garmin** | Ghép theo ngày | Bài chạy mang `workoutId` của giáo án, ghép chính xác |
| Lap, HR zone, thời tiết, giày, tập bổ trợ | **Garmin** | Runalyze một phần | Chi tiết hơn |
| Stream và chỉ số từng bài: decoupling, GAP, power | **Runalyze** | Garmin | Luồng hiện tại đã chạy ổn, không xây lại |
| Thể lực dài hạn: CTL, ATL, TSB, monotony | **Runalyze** | Không có | Garmin không có tương đương |
| Sẵn sàng marathon: marathon shape | **Runalyze** | Không có | Xét cả khối lượng và bài dài |
| Dự báo thành tích | **Runalyze** | Garmin, nêu để tham khảo | Gần kết quả thật hơn |
| Xu hướng VO2max | **Runalyze** | Garmin, không trộn thang đo | Đã có chuỗi dài |
| Vùng nhịp tim 1–5 | **Garmin** | Tính từ LTHR | Giáo án đặt mục tiêu theo vùng trên đồng hồ. Z2 là 138–146 bpm, app từng nói 118–143 |
| LTHR, FTP | **Config, VĐV xác nhận** | | Garmin lệch thì Dyno hỏi, không tự đổi |
| Cảm giác, đau, bận, mong muốn | **VĐV qua Telegram** | | Đứng trên mọi con số |

**Khi một bên hỏng:** dùng dự phòng và nói rõ, ví dụ "HRV lấy từ Runalyze". Không có dự phòng thì nói chưa có dữ liệu.
**Khi hai bên khác nhau:** Dyno dùng nguồn chính. Chỉ nêu cả hai khi bàn mục tiêu giải.

Mỗi bài chạy là một bản ghi: số đo và stream từ Runalyze, thêm `workoutId`, lap, HR zone và Training Load từ Garmin,
ghép theo giờ bắt đầu.

## 6. Kiến trúc

```mermaid
flowchart LR
    TG[Telegram] <--> D[Coach Dyno]
    D --> R[Đọc theo chủ đề]
    D --> P[Lịch hiệu lực]
    D --> W[Đề xuất ghi]
    R --> S[(SQLite)]
    P --> S
    W -- VĐV bấm xác nhận --> G[Garmin Gateway]
    J[Đồng bộ nền] --> G
    J --> S
    G <--> GC[Garmin Connect]
```

| Thành phần | Trách nhiệm |
|---|---|
| `app/agents/coach/garmin_client.py` | Nơi duy nhất gọi Garmin: phiên đăng nhập, danh sách hàm được phép, ngắt mạch |
| `app/agents/coach/garmin_topics.py` | Chuẩn hóa phản hồi Garmin, hàm thuần |
| `app/agents/coach/garmin_plan.py` | Đọc giáo án, dựng ngày tập, khối lượng tuần |
| `app/core/plan_store.py` | Lịch hai lớp, ghi lại mỗi thay đổi, hoàn tác |
| `app/agents/coach/load_source.py` | Một ACWR cho mọi luồng, có dự phòng |
| `app/agents/coach/planning_tools.py` | Công cụ chat: dời, hoàn tác, về giáo án gốc, xem lịch |
| Giai đoạn 2–3 | Danh mục chủ đề đọc, tìm lịch sử, ghi lên Garmin |

**Vì sao không đưa cả trăm hàm cho AI.** Model chọn sai nhiều hơn, tốn token và khó kiểm soát quyền ghi.
Dyno chỉ thấy bốn công cụ Garmin:

- `garmin_read(topic, from, to)`: đọc mọi chủ đề ở mục 4.
- `find_activities(...)`: tìm và so sánh trong lịch sử.
- `adjust_plan(...)`: đổi lịch trong app, có hiệu lực ngay.
- `publish_workout(...)`: tạo bản xem trước để đưa lên Garmin.

### Lịch hai lớp

`Giáo án Garmin (gốc, không sửa)` + `điều chỉnh của Dyno (có lý do)` = `lịch hiệu lực`

Briefing, phân tích bài và chat đều đọc lịch hiệu lực. Bỏ điều chỉnh là về lại giáo án gốc. Khi có giáo án
Garmin đang chạy, job tối Chủ Nhật không tự sinh lịch mới mà chỉ xem lại và đề xuất chỉnh.
Không có giáo án Garmin thì Dyno tự lập như hiện nay.

### Dữ liệu lưu

| Bảng | Nội dung |
|---|---|
| `plan_items` | Bài gốc từ Garmin và các bước |
| `training_plans` | Lịch hiệu lực mà mọi luồng đọc |
| `plan_changes` | Mỗi điều chỉnh: trước, sau, lý do. Dùng cho hoàn tác |
| `garmin_daily_metrics` | Sức khỏe mỗi ngày, thêm dải HRV nền, thời gian hồi phục, ACWR |
| `garmin_activities` (giai đoạn 2) | Tóm tắt lịch sử, ghép với bài Runalyze theo giờ bắt đầu |

Mọi bảng có `user_id`. Bảng cũ giữ nguyên trong lúc chuyển đổi.

### Dữ liệu sai phải lộ ra

- Không còn `_safe()`: phân biệt "Garmin không có" với "gọi lỗi" với "đổi cấu trúc".
- Trường quan trọng trống ba ngày liên tiếp thì báo trong log audit.
- Test chuẩn hóa dùng mẫu phản hồi thật đã xóa thông tin cá nhân.
- Dyno nói rõ dữ liệu cũ bao lâu, không đoán số thiếu.

## 7. Trải nghiệm trên Telegram

Nói tự nhiên là đủ. Vài lệnh tắt: `/homnay`, `/tuan`, `/hoiphuc`, `/giai`, `/garmin` (độ mới của dữ liệu).

**Buổi sáng.** Gửi khi giấc ngủ đã đồng bộ, trễ nhất 06:30, thay vì cứng 05:00.

> Sáng nay long run W13D7: 90' Z2 rồi 60' Z3.
> Anh ngủ 6g53, HRV 48, nhỉnh hơn mấy hôm trước. Đủ để chạy, nhưng 60' cuối cứ để cảm giác quyết định.
> `[Chạy như lịch] [Nhẹ hơn] [Dời ngày]`

**Đời chen vào**

> **VĐV:** thứ Tư bận cả ngày
> **Dyno:** Thứ Tư là Intervals 4×8' Z4, bài khóa của tuần. Dời sang thứ Năm thì vẫn cách long run hai ngày. Em đổi nhé?
> `[Đổi] [Bỏ bài này] [Cách khác]`
> 💾 Đã lưu trong app: W14D3 → 31/12
> `[Đưa lên đồng hồ]`

**Tạo bài mới**

> **VĐV:** tạo bài 6 lần 800m hồi phục 2 phút, thứ Năm
> **Dyno:** *Dyno · 6×800m*: 15' khởi động, 6×(800m Z4 + 2' nghỉ), 10' thả lỏng.
> `[Đưa lên Garmin] [Sửa]`
> ⌚ Đã lên lịch Garmin 31/12. Đồng bộ đồng hồ để thấy bài. `[Hoàn tác]`

**Hỏi lịch sử**

> **VĐV:** so long run tháng này với trước Techcombank
> **Dyno:** trả lời một câu kết luận, kèm hai hoặc ba con số so sánh được.

**Dyno chủ động nhắn khi nào.** Briefing, sau bài chạy, tổng kết tuần. Ngoài ra tối đa một tin mỗi ngày, và chỉ
khi tin đó có thể thay đổi quyết định. VĐV nói "đừng nhắc chuyện này" thì dừng.

## 8. An toàn khi ghi lên Garmin

1. Đổi lịch trong app: làm ngay. Ghi lên Garmin: luôn có nút xác nhận, chỉ chủ tài khoản bấm được.
2. Dyno chỉ sửa hoặc xóa bài do chính nó tạo, nhận diện bằng ID đã lưu và tên bắt đầu bằng `Dyno ·`.
3. Không động vào bài gốc của giáo án. Hệ quả: ngày đã đổi có thể hiện cả bài gốc lẫn bài Dyno trên đồng hồ.
4. Ghi xong đọc lại lịch. Khớp mới báo "⌚ Đã lên lịch". Bấm hai lần không tạo hai bài.
5. Hoàn tác gỡ lịch rồi xóa đúng bài đó.

## 9. Rủi ro

| Rủi ro | Cách xử lý |
|---|---|
| `garminconnect` không chính thức, Garmin có thể đổi hoặc chặn | Ghim phiên bản, ngắt mạch, dùng dữ liệu đã lưu, giữ Runalyze làm đường dự phòng |
| Phiên đăng nhập hỏng (đã gặp 25/12, tự đăng nhập lại được) | Báo Telegram khi cần đăng nhập lại, không thử dồn dập |
| Hai nguồn ghi trùng một bài | Ghép theo giờ bắt đầu và cự ly, không tạo bản ghi thứ hai |
| Bị giới hạn tần suất khi nạp lịch sử | Nạp ban đêm theo lô 100, có điểm dừng |
| Dữ liệu sức khỏe gửi cho Gemini | Chỉ gửi bản tóm tắt cần cho câu hỏi, không gửi tọa độ GPS |
| Token và khóa đang để quyền đọc cho mọi user trên máy (0644) | Chuyển về 0600 ở giai đoạn 1 |
| AI diễn giải quá mức | Số do code tính, AI chỉ giải thích; không chẩn đoán bệnh |

## 10. Kế hoạch thực hiện

### Giai đoạn 1: đúng và cùng lịch (trước 20:30 ngày 27/12)

| Việc | Kiểm tra |
|---|---|
| Gateway Garmin: danh sách hàm đọc, phân biệt trống với lỗi, token 0600 | Giả lập lỗi, không còn nuốt lỗi |
| Sửa Sleep Score, HRV đêm, stress, Training Status, Body Battery | Khớp số trên Garmin của sáu ngày |
| Đọc giáo án và giải, dựng lịch hiệu lực hai lớp | Đủ mọi bài từ 27/12 đến 17/01 |
| Job Chủ Nhật không tự sinh lịch khi có giáo án Garmin | Chạy thử trên bản sao DB |
| Chat và briefing đọc lịch hiệu lực; dời, bỏ, đổi bài và hoàn tác trong app | Hội thoại thử với Gemini |
| Briefing gửi khi có giấc ngủ, trễ nhất 06:30 | Thử ba trường hợp: có, chậm, mất kết nối |
| Áp bảng nguồn ở mục 5: một ACWR, có dự phòng | Tắt từng nguồn rồi kiểm tra câu trả lời |
| LTHR 164, FTP 310 W; nạp 68 bài còn thiếu từ Runalyze | Chạy thử trước, đối chiếu 519 km |

### Giai đoạn 2: hiểu sâu

Ghép bài theo `workoutId`, so từng lap và zone; `garmin_read`, `find_activities`; lịch sử nhiều năm; tính cả tập bổ trợ.
**Xong khi:** trả lời đúng 20 câu hỏi mẫu, đối chiếu được số liệu.

### Giai đoạn 3: lên đồng hồ

Tạo bài, đặt lịch, xác nhận bằng nút, hoàn tác.
**Xong khi:** một bài thử, có VĐV đồng ý trước, đi đủ vòng tạo, thấy trên lịch, gỡ sạch.

### Giai đoạn 4: đồng hành

Chiến thuật cho ngày 17/01, tập bổ trợ, hồi phục sau giải, nhắc đúng lúc.
**Xong khi:** VĐV thấy hữu ích. Phần chiến thuật giải làm trước, cần xong trước ngày 10/01.

Mỗi giai đoạn là một PR: test, thử trên bản sao DB, CI xanh, backup, deploy, theo dõi log. Có thể quay lại từng giai đoạn.
Từ nay đến 17/01 chỉ chỉnh giáo án nhỏ và theo ý VĐV. Đây là lúc giữ nhịp, không phải lúc thử nghiệm.

## 11. Đã chốt với VĐV (2026-12-26)

1. Giáo án Garmin là lịch gốc.
2. Mỗi lần ghi lên Garmin đều cần VĐV xác nhận.
3. Chấp nhận ngày đã đổi hiện hai bài trên đồng hồ; giáo án gốc giữ nguyên.
4. LTHR 164 bpm, FTP 310 W.
