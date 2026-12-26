# Garmin × Coach Dyno: thiết kế lại

Trạng thái: **đề xuất, chờ duyệt** · 2026-12-26 · Thay phần Garmin trong
[garmin-coach-planning](garmin-coach-planning.md), nối tiếp [dynamic-race-coach](dynamic-race-coach.md).

## 1. Kết luận

Garmin là nơi vận động viên (VĐV) đang sống: đồng hồ đeo 24/7, giáo án 16 tuần, lịch, giải đua và
3.611 hoạt động đều ở đó. Coach Dyno hiện chỉ lấy vài con số mỗi sáng, một phần bị sai, rồi tự nghĩ ra
một lịch khác. Thiết kế mới đảo lại:

1. **Garmin là nguồn sự thật** cho giáo án, lịch, bài chạy và sức khỏe.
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

**Một chỉ số, một nguồn**

| Chỉ số | Nguồn chính | Ghi chú |
|---|---|---|
| Giáo án, lịch, hồi phục, giấc ngủ | Garmin | |
| ACWR, Training Status | Garmin | Bỏ hai ACWR khác khỏi lời khuyên để không tự mâu thuẫn |
| CTL/ATL/TSB, marathon shape | Runalyze | Garmin không có tương đương |
| LTHR, FTP | Config, VĐV xác nhận | Garmin lệch thì Dyno hỏi, không tự đổi |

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
| `garmin/gateway.py` | Nơi duy nhất gọi Garmin: một phiên đăng nhập, danh sách hàm được phép, giãn nhịp, ngắt mạch |
| `garmin/topics.py` | Danh mục chủ đề: hàm nào, chuẩn hóa ra sao, bao lâu thì cũ |
| `garmin/sync.py` | Đồng bộ nền, nạp lịch sử theo lô, có thể chạy tiếp khi bị ngắt |
| `garmin/calendar.py` | Ghép giáo án gốc với điều chỉnh của Dyno |
| `garmin/publisher.py` | Ghi lên Garmin, đọc lại để kiểm tra, hoàn tác |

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
| `garmin_snapshots` | Mỗi chủ đề mỗi ngày: giá trị chuẩn hóa, giờ lấy, trạng thái `ok / empty / error` |
| `garmin_activities` | Tóm tắt lịch sử; ghép với bài Runalyze theo giờ bắt đầu để không trùng |
| `plan_items` | Bài gốc từ Garmin, các bước, vai trò |
| `plan_changes` | Mỗi điều chỉnh: trước, sau, lý do, trạng thái Garmin. Dùng cho hoàn tác |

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
| Bị giới hạn tần suất khi nạp lịch sử | Nạp ban đêm theo lô 100, có điểm dừng |
| Dữ liệu sức khỏe gửi cho Gemini | Chỉ gửi bản tóm tắt cần cho câu hỏi, không gửi tọa độ GPS |
| Token và khóa đang để quyền đọc cho mọi user trên máy (0644) | Chuyển về 0600 ở giai đoạn 1 |
| AI diễn giải quá mức | Số do code tính, AI chỉ giải thích; không chẩn đoán bệnh |

## 10. Lộ trình

| Giai đoạn | VĐV nhận được | Xong khi |
|---|---|---|
| **1. Đúng và cùng lịch** | Dyno thấy giáo án, giải và bài hôm nay; số liệu hồi phục đúng; briefing sau khi ngủ dậy | Lịch hiệu lực khớp Garmin tới 17/01; không còn trường trống do đọc sai |
| **2. Hiểu sâu** | So bài dự định với bài thật, lap và zone, tìm trong nhiều năm lịch sử, `garmin_read` | Trả lời đúng bộ 20 câu hỏi mẫu, có số liệu đối chiếu |
| **3. Lên đồng hồ** | Tạo bài, đặt lịch, hoàn tác từ Telegram | Một bài thử đi đủ vòng: tạo, thấy trên lịch, hoàn tác sạch |
| **4. Đồng hành** | Nhắc đúng lúc, chiến thuật giải, tập bổ trợ, hồi phục sau giải | VĐV thấy hữu ích sau hai tuần dùng |

Mỗi giai đoạn là một PR, dùng được ngay và quay lại được. Giai đoạn 1 cần xong trước 20:30 ngày 27/12.
Từ nay đến 17/01, thay đổi giáo án chỉ nhỏ và theo ý VĐV: ba tuần cuối là lúc giữ nhịp, không phải lúc thử nghiệm.

## 11. Cần VĐV quyết định

| Câu hỏi | Đề xuất |
|---|---|
| Lấy giáo án Garmin làm lịch gốc? | Có |
| Ghi lên Garmin cần xác nhận từng lần? | Có, đến khi VĐV tin tưởng |
| Ngày đã đổi hiện hai bài trên đồng hồ? | Chấp nhận, để giáo án gốc nguyên vẹn |
| Cập nhật LTHR 164, FTP 310 W? | Có, vì gần đây hơn; VĐV xác nhận |
