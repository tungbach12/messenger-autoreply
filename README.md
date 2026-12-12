# Hermes Messenger Auto-Reply

Bot trả lời theo ngữ cảnh cho inbox Messenger cá nhân, kèm dashboard riêng. Có thời gian chờ, Bot/Mimic, nhãn `[bot]` tùy chọn, hàng chờ trực tiếp, hoãn/hủy/trả lời ngay và lịch sử phân trang. **Cài mới chỉ soạn nháp, không gửi thật** cho đến khi bạn bật `MESSENGER_LIVE_SEND=1`.

Đây là tích hợp qua giao diện web, **không phải API chính thức của Meta cho inbox cá nhân**. Chỉ dùng với tài khoản bạn được phép quản lý, trong phạm vi Meta cho phép ([điều khoản](https://www.facebook.com/terms.php)). Không có cơ chế vượt đăng nhập, PIN, checkpoint hay mã hóa. Giao diện Meta có thể đổi. Mở chat khi đến hạn có thể đánh dấu Seen, kể cả khi chỉ soạn nháp. Repo không chứa tài khoản, dữ liệu chat hay browser profile của người vận hành.

## 1. Chuẩn bị Ubuntu và Hermes

Bản này được kiểm thử trên Ubuntu với Python 3.12 và Chromium Snap chạy sandbox. Không dùng `--no-sandbox`. Nếu VPS là máy headless, cần một phiên desktop Linux riêng để đăng nhập lần đầu (xem bước 3).

```bash
sudo apt update
sudo apt install -y git python3 python3-venv
sudo snap install chromium  # bỏ qua nếu /snap/bin/chromium đã có
```

Cài [Hermes Agent](https://hermes-agent.nousresearch.com/docs/) theo tài liệu chính thức. Thiết lập provider/model hợp lệ trên máy này; không đưa API key vào repo. Từ shell người dùng chạy dịch vụ, kiểm tra `hermes --version`. Watcher mặc định gọi `~/.local/bin/hermes`; nếu khác, dùng `MESSENGER_HERMES` trỏ tới executable tuyệt đối.

## 2. Clone, tạo môi trường và hồ sơ soạn tin

Repo là private: đăng nhập GitHub CLI (`gh auth login`) hoặc dùng SSH key có quyền đọc repo.

```bash
install -d -m 700 "$HOME/.local/share"
gh repo clone tungbach12/messenger-autoreply "$HOME/.local/share/hermes-messenger-autoreply"
cd "$HOME/.local/share/hermes-messenger-autoreply"
env -u PYTHONPATH -u PYTHONHOME /usr/bin/python3 -m venv .venv
env -u PYTHONPATH -u PYTHONHOME .venv/bin/python -m pip install -r requirements.txt
cp -n config.example.json config.local.json
chmod 600 config.local.json
bash scripts/test.sh
bash scripts/test.sh --browser
```

Lần đầu, tạo một Hermes profile mới cho luồng **Chat khác**. Không ghi đè hồ sơ đang chạy ở bản cài khác. Nếu tên `messengerreply` đã tồn tại, chọn tên riêng và sửa `generic_profile` trong `config.local.json`.

```bash
hermes profile create messengerreply --no-alias --no-skills
install -m 600 profiles/SOUL.md "$HOME/.hermes/profiles/messengerreply/SOUL.md"
hermes -p messengerreply config set platform_toolsets.cli '[]'
hermes -p messengerreply model
```

Chọn provider/model tại đây nếu profile chưa dùng được model. Kiểm tra `hermes -p messengerreply config get platform_toolsets.cli` trả `[]`, rồi thử một câu giả lập bằng `hermes -p messengerreply chat --oneshot --source tool -Q --format stream-json --query-file -`, nhập JSON `{"incoming":["tối đi cà phê không?"],"reply_mode":"mimic"}` rồi kết thúc stdin bằng `Ctrl+D`. Kiểm tra có sự kiện `result`, không có lời gọi tool. Chỉ gửi dữ liệu thật tới provider mà bạn tin cậy.

Trong `config.local.json`, đổi `owner_name` thành tên của bạn. Cài cơ bản dùng luồng **Chat khác**; đọc [cấu hình từng người](docs/configuration.md) nếu muốn hồ sơ riêng, tên người gửi rút gọn hoặc Hindsight.

## 3. Đăng nhập Messenger một lần

Dùng **cùng tài khoản Linux** với dịch vụ. Chưa bật watcher hoặc dừng nó nếu đang chạy; không mở hai Chromium dùng cùng profile.

```bash
install -d -m 700 "$HOME/snap/chromium/common/hermes-messenger-autoreply"
/snap/bin/chromium --user-data-dir="$HOME/snap/chromium/common/hermes-messenger-autoreply" 'https://www.facebook.com/messages/'
```

Chạy trong phiên desktop đồ họa **trên máy cài**. Với VPS headless, dùng desktop từ xa riêng qua SSH/Tailscale hoặc tunnel SSH tới VNC chỉ bind loopback; không công khai VNC/noVNC hay DevTools. Trên Chromium, tự đăng nhập và tự nhập PIN/2FA nếu Meta yêu cầu. Xác nhận inbox đã tải, không còn hộp thoại xác minh, rồi thoát hoàn toàn Chromium. Không chép cookie/profile từ máy khác. Nếu chọn đường dẫn profile riêng, dùng cùng `MESSENGER_BROWSER_PROFILE` lúc chạy watcher và lúc đăng nhập.

## 4. Chạy dashboard và watcher ở chế độ nháp

```bash
install -d -m 700 "$HOME/.config/hermes-messenger-autoreply" "$HOME/.config/systemd/user"
cp -n deploy/runtime.env.example "$HOME/.config/hermes-messenger-autoreply/runtime.env"
chmod 600 "$HOME/.config/hermes-messenger-autoreply/runtime.env"
install -m 644 deploy/hermes-messenger-{web,watcher}.service "$HOME/.config/systemd/user/"
systemctl --user daemon-reload
systemctl --user enable --now hermes-messenger-web.service hermes-messenger-watcher.service
journalctl --user -u hermes-messenger-watcher.service -n 30 --no-pager
```

Nếu muốn user service sống khi logout, quản trị viên có thể bật linger riêng cho user này: `sudo loginctl enable-linger "$USER"`. Nếu clone sang đường dẫn khác, sửa `WorkingDirectory` và `ExecStart` trong hai unit ở thư mục user trước khi load. Nếu cổng `16082` đã được dùng, đặt `--port` khác cho đúng unit web rồi đối chiếu cả SSH tunnel hoặc Serve; không dừng dịch vụ đang có chỉ để thử bản mới. Không dùng chung state/profile với bản cũ.

Mở dashboard: trên chính máy đó vào `http://127.0.0.1:16082/`; từ thiết bị khác, giữ tunnel SSH chạy:

```bash
ssh -N -o ExitOnForwardFailure=yes -L 127.0.0.1:16082:127.0.0.1:16082 user@your-server
```

Sau đó mở `http://127.0.0.1:16082/` trên thiết bị của bạn. Tùy chọn [HTTPS riêng qua Tailscale](docs/configuration.md#https-riêng-qua-tailscale). Không bind dashboard ra mạng công cộng.

Trong **Cài đặt**, thử tin giả lập. Chọn thời gian chờ, Bot hoặc Mimic và nhãn `[bot]`. Muốn thử luồng Messenger, nhờ một tài khoản thử có đồng ý gửi **tin mới** sau khi watcher hiện `inbox-list ready`. Xem **Trực tiếp** → **Lịch sử**: `Chỉ soạn · chưa gửi` là kết quả đúng. Bot không gửi bù tin có sẵn lúc khởi động; 0 giây chỉ bỏ thời gian chờ, vẫn có nhịp quét và thời gian soạn. Lượt nháp đã xử lý không tự gửi lại khi bật gửi thật.

## 5. Bật gửi thật sau khi kiểm thử

Trong `~/.config/hermes-messenger-autoreply/runtime.env`, đổi `MESSENGER_LIVE_SEND=0` thành `MESSENGER_LIVE_SEND=1`. Sau đó:

```bash
systemctl --user restart hermes-messenger-watcher.service
systemctl --user is-active hermes-messenger-watcher.service hermes-messenger-web.service
journalctl --user -u hermes-messenger-watcher.service -f
```

Chọn phạm vi trước khi bật: **Chat khác** là hồ sơ chung cho các chat trực tiếp đủ điều kiện, không chỉ một người. Tắt **Tự trả lời** cho hồ sơ này nếu chỉ muốn các hồ sơ riêng được phép gửi. Người dùng kiểm tra một tin mới trong chat thử: chờ dashboard ghi `Đã hiện trong chat`, rồi tự mở lại đúng chat để đối chiếu. Trạng thái đó không chứng minh người nhận đã đọc. Bot không tự gửi lại lượt ở trạng thái **Chưa xác nhận gửi**.

Dừng gửi nhanh: `systemctl --user stop hermes-messenger-watcher.service`. Muốn đọc/soạn lại mà không gửi, đặt `MESSENGER_LIVE_SEND=0` rồi khởi động watcher. Dashboard có thể chạy độc lập. Xem thêm [cấu hình, dữ liệu và xử lý lỗi](docs/configuration.md).
