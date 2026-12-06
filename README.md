# Pi 4 Rclone GUI — Google Shared Drive & Multi-Service Account Rotation

Công cụ quản trị **Rclone có giao diện Web (Web GUI)** đóng gói sẵn bằng Docker, được thiết kế tối ưu riêng cho **Raspberry Pi 4 (64-bit / `arm64`, 4GB RAM)** để đồng bộ dữ liệu tự động lên **Google Drive Bộ nhớ dùng chung (Shared Drives)** thông qua **nhiều Service Account (SA) xoay vòng**.

---

## ✨ Tính năng nổi bật

1. **Tự động xoay vòng nhiều Service Account (Multi-SA Rotation):**
   - Kéo & thả hàng loạt file `.json` của Service Account cùng lúc.
   - Theo dõi chính xác dung lượng upload trong **24 giờ gần nhất** của từng SA.
   - Kết hợp cờ `--drive-stop-on-upload-limit` và cơ chế **chủ động đổi SA ở ngưỡng an toàn (mặc định `720 GB / 24h`)**: Khi 1 SA sắp chạm trần `750 GB/ngày` của Google, hệ thống tự cho SA đó nghỉ Cooldown 24h, chuyển sang SA tiếp theo và **tiếp tục đồng bộ nối tiếp ngay lập tức**.
   - Nút **Copy toàn bộ Email SA** 1 chạm để dán nhanh vào Google Group hoặc danh sách thành viên của Bộ nhớ dùng chung.

2. **Quét & Kiểm tra quyền Bộ nhớ dùng chung (Shared Drive) tự động:**
   - Tự động gọi Rclone liệt kê toàn bộ các *Bộ nhớ dùng chung* mà SA đang tham gia — không cần mò `team_drive` ID thủ công.
   - Công cụ **Kiểm tra toàn bộ SA** giúp phát hiện ngay nếu có SA nào trong nhóm quên chưa được cấp quyền vào Shared Drive.

3. **Duyệt cây thư mục trực quan & Lập lịch Cron:**
   - Chọn thư mục nguồn trên Raspberry Pi (`/data`) và duyệt/tạo thư mục đích trực tiếp trên Google Shared Drive.
   - Hỗ trợ chế độ `COPY` (an toàn nhất), `SYNC` (đồng bộ 1 chiều), `MOVE` và `DRY-RUN` (chạy thử).
   - Đặt lịch Cron linh hoạt, giới hạn băng thông (`--bwlimit`) theo khung giờ để không làm nghẽn mạng gia đình.

4. **Siêu nhẹ cho Raspberry Pi 4:**
   - Image đa kiến trúc (`linux/arm64` cho Pi 4 & `linux/amd64` cho PC).
   - Khi nghỉ (Idle) chỉ tiêu thụ **~50–70 MB RAM**; khi đang tải với cấu hình chuẩn (`4 luồng × 32MB chunk`) chỉ tốn **~180–250 MB RAM**, giải phóng 100% RAM của tiến trình `rclone` về cho Pi ngay khi Job kết thúc.
   - Tích hợp bảo mật mật khẩu qua `.env` và cảnh báo tự động qua **Telegram Bot**.

---

## 🛠️ Chuẩn bị phía Google Cloud & Shared Drive

Để tránh lỗi `403` hoặc `404` khi đồng bộ bằng Service Account:

1. Trong **Google Cloud Console** (nơi bạn tạo các Service Account): Hãy đảm bảo đã **Enable (Bật) Google Drive API**.
2. Tải các file khóa `.json` của Service Account về máy tính.
3. Mở **Google Drive → Bộ nhớ dùng chung (Shared Drives)**:
   - Chuột phải vào Bộ nhớ dùng chung → **Quản lý thành viên (Manage members)**.
   - Thêm email của các Service Account (`xxx@project-id.iam.gserviceaccount.com`) — hoặc thêm 1 **Google Group** chứa toàn bộ email các SA này — với quyền **Người quản lý nội dung (Content Manager)**.
   > **Mẹo:** Khi bạn dùng từ 10–50 Service Account trở lên, hãy tạo 1 Google Group, cho tất cả email SA vào Group đó, rồi chỉ cần thêm địa chỉ email của Group vào Bộ nhớ dùng chung là xong!

---

## 🚀 Hướng dẫn triển khai lên Raspberry Pi 4

### Bước 1: Đưa mã nguồn lên Raspberry Pi 4
Chép thư mục dự án này sang Pi 4 (qua `git clone`, `scp`, WinSCP hoặc SMB):

```bash
cd ~/Rclone-GUI-Docker
cp .env.example .env
```

### Bước 2: Chỉnh sửa file `.env` và thư mục dữ liệu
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
```

* Trong đó `PI_DATA_PATH` là đường dẫn thư mục gốc hoặc ổ cứng gắn ngoài trên Pi 4 mà bạn muốn đồng bộ lên Google Drive.
* Nếu bạn có **nhiều thư mục nằm rải rác** trên Pi, bạn có thể khai báo thêm trong `docker-compose.yml` dưới mục `volumes:`:
  ```yaml
  volumes:
    - ./config:/config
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

Quy trình sử dụng lần đầu (chỉ mất ~2 phút):
1. Đăng nhập bằng `APP_PASSWORD` đã đặt trong `.env`.
2. Vào tab **🔑 Service Accounts** → Kéo thả toàn bộ các file `.json` vào.
3. Vào tab **☁️ Bộ nhớ dùng chung** → Bấm **🔍 Quét tự động từ Google Drive** → Bấm **🛡 Kiểm tra toàn bộ SA** để chắc chắn 100% SA đều có quyền ghi.
4. Vào tab **⏱️ Tác vụ & Lịch Cron** → Bấm **+ Thêm tác vụ mới**, chọn thư mục nguồn trên Pi, chọn Shared Drive đích, đặt lịch Cron và bấm **🧪 Dry-run** hoặc **▶ Chạy ngay**!

---

## 🔄 Cập nhật hoặc Sao lưu

* Toàn bộ dữ liệu cấu hình, database lịch chạy và các file `.json` Service Account đều nằm gọn trong thư mục `./config`. Chỉ cần sao lưu thư mục `./config` này là giữ nguyên toàn bộ hệ thống.
* Để cập nhật phiên bản mới trên Pi 4:
  ```bash
  docker compose down
  docker compose up -d --build
  ```
