# Pi 4 Rclone GUI — Google Shared Drive Sync & Server-Side Clone

Công cụ quản trị **Rclone có giao diện Web (Web GUI)** đóng gói sẵn bằng Docker, được thiết kế tối ưu riêng cho **Raspberry Pi 4 (64-bit / `arm64`, 4GB RAM)** để:
1. Đồng bộ dữ liệu (thư mục hoặc file đơn lẻ) từ Pi lên **Google Drive Bộ nhớ dùng chung (Shared Drives)**.
2. **Clone trực tiếp từ Shared Drive này sang Shared Drive khác (Server-Side Copy / Site-by-Site)** ngay trên máy chủ Google mà không tốn băng thông tải về/đẩy lên của Pi.
3. Tự động xoay vòng hàng loạt **Service Account (SA)** khi chạm trần băng thông 750GB/ngày.

---

## ✨ Tính năng nổi bật

1. **Clone Shared Drive ⇄ Shared Drive (Server-Side Copy — Site-by-Site):**
   - Nhân bản cả **thư mục** hoặc **từng file đơn lẻ** từ Bộ nhớ dùng chung nguồn sang Bộ nhớ dùng chung đích trực tiếp trên hạ tầng Google (`--drive-server-side-across-configs`).
   - **Không tải về local và không upload ngược từ Pi** (tiết kiệm 100% băng thông mạng gia đình và I/O thẻ nhớ/ổ cứng trên Pi, tốc độ cực nhanh).
   - Tự động theo dõi dung lượng `serverSideCopyBytes` và **xoay vòng Service Account** khi chạm ngưỡng 720GB/24h (do Google vẫn tính quota 750GB/ngày/SA đối với tác vụ copy server-side).

2. **Nạp & Tự động xoay vòng nhiều Service Account (Multi-SA Rotation):**
   - **Hỗ trợ cả 2 cách nạp SA:**
     - **Mount trực tiếp thư mục SA có sẵn trên Pi (`PI_SA_PATH` trong `config.env`):** Gắn thẳng thư mục chứa hàng trăm file `0.json, 1.json...` trên Pi vào `/host_sa:ro` (chỉ đọc), tự động quét khi khởi động container và có nút quét lại / chọn thư mục con (`accounts/`) ngay trên Web GUI.
     - **Kéo & thả trực tiếp trên Web GUI:** Upload hàng loạt file `.json` từ trình duyệt.
   - Tự động sắp xếp theo thứ tự số tự nhiên (`0.json, 1.json, 2.json... 10.json`) và lọc trùng theo `client_email`.
   - **Xoay vòng mượt không cắt ngang file lớn (`--cutoff-mode=soft`):** Khi chạm ngưỡng an toàn 720GB/24h, Rclone ngừng nhận file mới nhưng tải nốt file đang dở tới 100% rồi mới đổi sang SA tiếp theo (không làm tăng RAM đệm của Pi và không phải tải lại file lớn từ đầu).
   - **Khóa SA độc lập & Hàng đợi Job (Job Queue):** Các tiến trình chạy song song tự động khóa SA riêng biệt không đụng độ nhau; hỗ trợ giới hạn số Job chạy đồng thời tối đa trên Pi 4 để tránh nghẽn I/O ổ cứng USB.
   - Nút **Copy toàn bộ Email SA** 1 chạm để dán nhanh vào Google Group hoặc danh sách thành viên của Bộ nhớ dùng chung.

3. **Tối ưu chuyên sâu cho Google Shared Drive & Lập lịch Cron:**
   - **Hỗ trợ cả ID gốc Bộ nhớ dùng chung (`0A...`) lẫn ID Thư mục con (`1...`) & Link URL:** Khi thêm thủ công, bạn có thể dán trực tiếp link `https://drive.google.com/drive/folders/...`, mã ID gốc của Shared Drive (`0A...PVA` → dùng `team_drive`), hoặc mã **ID của một Thư mục con nằm trong Shared Drive** (`1...` → tự động chuyển sang `root_folder_id`).
   - **Kiểm tra dung lượng & Trần 400.000 mục của Shared Drive:** Đếm trực tiếp tổng dung lượng và số lượng file trên từng Bộ nhớ dùng chung (`📊 Đếm file`) kèm thanh cảnh báo giới hạn 400.000 mục của Google.
   - Tích hợp tùy chọn `--tpslimit` (chống lỗi `403 Rate Limit` khi đồng bộ hàng vạn file nhỏ) và `--fast-list` (tăng tốc quét thư mục lớn).
   - Duyệt cây dữ liệu trên Raspberry Pi (`/data`) và trên Google Shared Drive nguồn để **chọn cả thư mục** hoặc **chọn từng tệp tin đơn lẻ** (kèm ô tìm kiếm lọc nhanh).
   - Hỗ trợ chế độ `COPY`, `SYNC`, `MOVE` và `DRY-RUN` (chạy thử) cùng bộ lập lịch Cron tự động.

4. **Bảo mật nâng cao, Bảo vệ thẻ nhớ SD & Giám sát phần cứng Pi 4:**
   - **Chống dò mật khẩu (Brute-Force) & Thu hồi Phiên:** Tự động tạm khóa IP 5 phút nếu nhập sai mật khẩu quá 5 lần; thu hồi hiệu lực token ngay phía server khi bấm Đăng xuất; ẩn bảo mật Telegram Bot Token trên giao diện Web.
   - **Giới hạn thời gian phiên đăng nhập (mặc định 30 phút):** Có đồng hồ đếm ngược trên giao diện, tự động đăng xuất khi hết giờ và tùy chỉnh trực tiếp tại mục **"📜 Lịch sử & Cài đặt"**.
   - **Bảo vệ 100% thẻ nhớ MicroSD (`/dev/shm` RAM Disk) & Tự động dọn SQLite:** Toàn bộ file cấu hình Rclone tạm thời được sinh trên RAM Disk `/dev/shm` (không phát sinh chu kỳ ghi/xóa lên thẻ nhớ SD); tự động giữ lại số lượng bản ghi lịch sử tối ưu (mặc định 200 phiên) để database luôn gọn nhẹ.
   - **Giám sát sức khỏe Pi 4 trực tiếp:** Hiển thị Nhiệt độ CPU (`°C`), mức dùng RAM, dung lượng trống ổ `/data` ngay trên Dashboard.
   - Sử dụng file cấu hình tường minh `config.env` chuẩn ASCII + Unix LF. Khi nghỉ (Idle) chỉ tốn **~50–70 MB RAM**; giải phóng 100% RAM của tiến trình `rclone` ngay khi Job kết thúc.

---

## 🛠️ Chuẩn bị phía Google Cloud & Shared Drive

1. Trong **Google Cloud Console**: Bật **Google Drive API** trên project chứa Service Account.
2. Mở **Google Drive → Bộ nhớ dùng chung (Shared Drives)** → **Quản lý thành viên**:
   - **Với tác vụ Pi → Shared Drive:** Thêm email các SA (hoặc Google Group chứa các SA) vào Shared Drive đích với quyền **Người quản lý nội dung (Content Manager)**.
   - **Với tác vụ Clone Shared Drive A → Shared Drive B (Server-Side):** Nhóm SA đang dùng phải có ít nhất quyền **Người xem (Viewer)** ở Shared Drive nguồn (A) và quyền **Người quản lý nội dung (Content Manager)** ở Shared Drive đích (B).

---

## 🚀 Hướng dẫn triển khai lên Raspberry Pi 4

### Bước 1: Tạo file cấu hình `config.env`
Trên Raspberry Pi 4:

```bash
cd ~/Rclone-GUI-Docker
cp config.env.example config.env
nano config.env
```
*(Nếu bạn nâng cấp từ bản cũ đang dùng `.env`, chỉ cần đổi tên `mv .env config.env`).*

### Bước 2: Chỉnh sửa thông số trong `config.env`
```env
APP_PORT=8080
TZ=Asia/Ho_Chi_Minh
APP_PASSWORD=mat_khau_cua_ban
SESSION_TIMEOUT_MINUTES=30
SECRET_KEY=chuoi_bi_mat_ngau_nhien_bat_ky
SA_DAILY_LIMIT_GB=720
PI_DATA_PATH=/mnt/hdd_data
PI_SA_PATH=/home/rappergi/SA
```

* `SESSION_TIMEOUT_MINUTES`: Thời gian hết hạn phiên đăng nhập mặc định (30 phút). Sau khi vào Web, bạn có thể chỉnh lại tùy ý trong tab **Lịch sử & Cài đặt**.
* `PI_DATA_PATH`: Đường dẫn thư mục dữ liệu trên Pi muốn mount vào `/data`.
* `PI_SA_PATH`: Đường dẫn thư mục chứa sẵn các file `.json` Service Account trên Pi (mount chỉ đọc vào `/host_sa`).

### Bước 3: Build và khởi chạy bằng Docker Compose với `config.env`

```bash
docker compose --env-file config.env up -d --build
```

> **Mẹo tiện lợi:** Nếu muốn gõ ngắn gọn `docker compose up -d --build` mà không cần truyền cờ `--env-file config.env` mỗi lần, bạn chỉ cần tạo một liên kết mềm 1 lần duy nhất trên Pi:
> ```bash
> ln -sf config.env .env
> ```

Kiểm tra trạng thái hoạt động:
```bash
docker compose --env-file config.env ps
docker compose --env-file config.env logs -f
```

### Bước 4: Sử dụng trên giao diện Web GUI
Truy cập `http://<IP-CUA-RASPBERRY-PI>:8080`:
* **Đồng bộ từ Pi lên Drive:** Bấm **+ Đồng bộ Pi → Drive** → Chọn thư mục hoặc file lẻ trên Pi → Chọn Shared Drive đích → Lưu & Chạy.
* **Clone giữa 2 Shared Drive (Server-Side):** Bấm **☁️⇄☁️ Clone Shared Drive** → Chọn Shared Drive nguồn (và thư mục/file nguồn) → Chọn Shared Drive đích → Bấm **🧪 Dry-run** hoặc **▶ Chạy ngay**.
* **Đổi thời gian tự động Logout:** Vào tab **📜 Lịch sử & Cài đặt** → Sửa ô *Thời gian tự động hết hạn phiên đăng nhập Web (Phút)* → **💾 Lưu cài đặt** (có hiệu lực ngay lập tức).

---

## 🔄 Cập nhật phiên bản mới trên Pi 4

```bash
git pull
docker compose --env-file config.env up -d --build
```
