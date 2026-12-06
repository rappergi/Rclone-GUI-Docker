# Pi 4 Rclone GUI — Google Shared Drive & Multi-Service Account Rotation

Công cụ quản trị **Rclone có giao diện Web (Web GUI)** đóng gói sẵn bằng Docker, được thiết kế tối ưu riêng cho **Raspberry Pi 4 (64-bit / `arm64`, 4GB RAM)** để đồng bộ dữ liệu tự động lên **Google Drive Bộ nhớ dùng chung (Shared Drives)** thông qua **nhiều Service Account (SA) xoay vòng**.

---

## ✨ Tính năng nổi bật

1. **Nạp & Tự động xoay vòng nhiều Service Account (Multi-SA Rotation):**
   - **Hỗ trợ cả 2 cách nạp SA:**
     - **Mount trực tiếp thư mục SA có sẵn trên Pi (`PI_SA_PATH`):** Gắn thẳng thư mục chứa hàng trăm file `0.json, 1.json...` trên Pi vào `/host_sa:ro` (chỉ đọc, không nhân bản tốn dung lượng), tự động quét khi khởi động container và có nút quét lại / chọn thư mục con (`accounts/`) ngay trên Web GUI.
     - **Kéo & thả trực tiếp trên Web GUI:** Upload hàng loạt file `.json` từ máy tính qua trình duyệt.
   - Tự động sắp xếp theo thứ tự số tự nhiên (`0.json, 1.json, 2.json... 10.json`) và lọc trùng theo `client_email`.
   - Theo dõi chính xác dung lượng upload trong **24 giờ gần nhất** của từng SA.
   - Kết hợp cờ `--drive-stop-on-upload-limit` và cơ chế **chủ động đổi SA ở ngưỡng an toàn (mặc định `720 GB / 24h`)**: Khi 1 SA sắp chạm trần `750 GB/ngày` của Google, hệ thống tự cho SA đó nghỉ Cooldown 24h, chuyển sang SA tiếp theo và **tiếp tục đồng bộ nối tiếp ngay lập tức**.
   - Nút **Copy toàn bộ Email SA** 1 chạm để dán nhanh vào Google Group hoặc danh sách thành viên của Bộ nhớ dùng chung.

2. **Quét & Kiểm tra quyền Bộ nhớ dùng chung (Shared Drive) tự động:**
   - Tự động gọi Rclone liệt kê toàn bộ các *Bộ nhớ dùng chung* mà SA đang tham gia — không cần mò `team_drive` ID thủ công.
   - Công cụ **Kiểm tra toàn bộ SA** giúp phát hiện ngay nếu có SA nào trong nhóm quên chưa được cấp quyền vào Shared Drive.

3. **Chọn Thư mục hoặc File đơn lẻ trực quan & Lập lịch Cron:**
   - Trình duyệt cây dữ liệu trên Raspberry Pi (`/data`) hỗ trợ **chọn cả thư mục** hoặc **chọn từng tệp tin đơn lẻ** (hiển thị dung lượng file và có ô tìm kiếm lọc nhanh tên file/thư mục).
   - Duyệt và tạo thư mục đích trực tiếp trên Google Shared Drive.
   - Hỗ trợ chế độ `COPY` (an toàn nhất), `SYNC` (đồng bộ 1 chiều), `MOVE` và `DRY-RUN` (chạy thử). Khi chọn nguồn là **file đơn lẻ**, hệ thống tự bảo vệ tránh xung đột cờ `--exclude` và không xóa nhầm các file khác trong thư mục đích trên Drive.
   - Đặt lịch Cron linh hoạt, giới hạn băng thông (`--bwlimit`) theo khung giờ để không làm nghẽn mạng gia đình.

4. **Siêu nhẹ & Ổn định cho Raspberry Pi 4 / NAS:**
   - Image đa kiến trúc (`linux/arm64` cho Pi 4 & `linux/amd64` cho PC), cấu hình sẵn `network: host` lúc build và `dns: [8.8.8.8, 1.1.1.1]` để không bị lỗi phân giải DNS trên các bản OS NAS (OMV, CasaOS, Pi-hole, Tailscale...).
   - Toàn bộ các file cấu hình CLI (`.env.example`, `docker-compose.yml`, `Dockerfile`) chuẩn hóa ASCII + Unix LF để không bao giờ bị lỗi font khi mở bằng `nano`/SSH.
   - Khi nghỉ (Idle) chỉ tiêu thụ **~50–70 MB RAM**; giải phóng 100% RAM của tiến trình `rclone` về cho Pi ngay khi Job kết thúc.
   - Tích hợp bảo mật mật khẩu qua `.env` và cảnh báo tự động qua **Telegram Bot**.

---

## 🛠️ Chuẩn bị phía Google Cloud & Shared Drive

Để tránh lỗi `403` hoặc `404` khi đồng bộ bằng Service Account:

1. Trong **Google Cloud Console** (nơi bạn tạo các Service Account): Hãy đảm bảo đã **Enable (Bật) Google Drive API**.
2. Mở **Google Drive → Bộ nhớ dùng chung (Shared Drives)**:
   - Chuột phải vào Bộ nhớ dùng chung → **Quản lý thành viên (Manage members)**.
   - Thêm email của các Service Account (`xxx@project-id.iam.gserviceaccount.com`) — hoặc thêm 1 **Google Group** chứa toàn bộ email các SA này — với quyền **Người quản lý nội dung (Content Manager)**.
   > **Mẹo:** Khi bạn dùng từ 10–100+ Service Account, hãy tạo 1 Google Group, cho tất cả email SA vào Group đó, rồi chỉ cần thêm địa chỉ email của Group vào Bộ nhớ dùng chung là xong!

---

## 🚀 Hướng dẫn triển khai lên Raspberry Pi 4

### Bước 1: Đưa mã nguồn lên Raspberry Pi 4
Clone hoặc cập nhật repo trên Pi 4:

```bash
cd ~/Rclone-GUI-Docker
cp .env.example .env
```

### Bước 2: Chỉnh sửa file `.env` (Thư mục dữ liệu & Thư mục SA có sẵn)
Mở file `.env` trên Pi 4:

```bash
nano .env
```

Cấu hình các thông số chính:
```env
APP_PORT=8080
TZ=Asia/Ho_Chi_Minh
APP_PASSWORD=mat_khau_cua_ban
SECRET_KEY=chuoi_bi_mat_ngau_nhien_bat_ky
SA_DAILY_LIMIT_GB=720
PI_DATA_PATH=/mnt/hdd_data
PI_SA_PATH=/home/rappergi/SA
```

* `PI_DATA_PATH`: Đường dẫn thư mục gốc hoặc ổ cứng gắn ngoài trên Pi 4 chứa các thư mục / file bạn muốn đồng bộ lên Google Drive (được mount vào `/data`).
* `PI_SA_PATH`: Đường dẫn thư mục chứa sẵn các file `.json` Service Account trên Pi 4 (ví dụ `/home/rappergi/SA`). Hệ thống sẽ mount ở chế độ chỉ đọc (`:ro`) vào `/host_sa` và **tự động nạp toàn bộ SA ngay khi container khởi động**.
* Nếu bạn có **nhiều ổ cứng/thư mục dữ liệu nằm rải rác** trên Pi, bạn có thể khai báo thêm trong `docker-compose.yml` dưới mục `volumes:`:
  ```yaml
  volumes:
    - ./config:/config
    - ${PI_SA_PATH:-./sa_host}:/host_sa:ro
    - /mnt/usb_hdd:/data/usb_hdd:ro
    - /home/pi/camera_records:/data/camera:ro
  ```
  *(Giữ hậu tố `:ro` để khóa chỉ đọc dữ liệu gốc trên Pi nếu bạn chỉ dùng chế độ `COPY` hoặc `SYNC` từ Pi lên Drive).*

### Bước 3: Build và khởi chạy bằng Docker Compose trên Pi 4

```bash
docker compose up -d --build
```

Kiểm tra trạng thái hoạt động:
```bash
docker compose ps
docker compose logs -f
```

### Bước 4: Truy cập giao diện Web GUI
Mở trình duyệt trong mạng LAN (hoặc qua Tailscale) tại địa chỉ:
```text
http://<IP-CUA-RASPBERRY-PI>:8080
```

Quy trình sử dụng:
1. Đăng nhập bằng `APP_PASSWORD` đã đặt trong `.env`.
2. Vào tab **🔑 Service Accounts**:
   - Nếu đã cấu hình `PI_SA_PATH`, danh sách SA từ Pi đã được nạp sẵn tự động. Khi bạn chép thêm file `.json` mới vào thư mục trên Pi, chỉ cần bấm **🔄 Quét & Nạp SA từ Pi** (có thể chọn quét cả thư mục con như `accounts/`).
   - Hoặc kéo thả thêm file `.json` bất kỳ trực tiếp trên trình duyệt.
3. Vào tab **☁️ Bộ nhớ dùng chung** → Bấm **🔍 Quét tự động từ Google Drive** → Bấm **🛡 Kiểm tra toàn bộ SA** để xác nhận 100% SA có quyền ghi.
4. Vào tab **⏱️ Tác vụ & Lịch Cron** → Bấm **+ Thêm tác vụ mới** → Bấm **📂 Chọn Thư mục / File** để chọn cả thư mục hoặc 1 file đơn lẻ trên Pi, chọn Shared Drive đích, đặt lịch Cron và bấm **🧪 Dry-run** hoặc **▶ Chạy ngay**!

---

## 🔄 Cập nhật hoặc Sao lưu

* Toàn bộ database lịch chạy, cài đặt Telegram và các file cấu hình nằm gọn trong `./config` (cùng thư mục gốc `PI_SA_PATH` của bạn trên Pi).
* Để cập nhật phiên bản mới từ Git trên Pi 4:
  ```bash
  git pull
  docker compose up -d --build
  ```
