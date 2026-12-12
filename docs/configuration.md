# Cấu hình và vận hành

## Hồ sơ riêng theo cuộc chat

`config.local.json` bị Git bỏ qua. Giữ `contacts: []` nếu chỉ muốn một hồ sơ **Chat khác**. Để thêm một hồ sơ, mở chat 1:1 đã xác minh trong Messenger, lấy đúng ID số ở cuối `/messages/e2ee/t/…/` và tên chat đang hiện. Không suy ra từ tên hiển thị khi có hai tài khoản trùng tên. Ví dụ bên dưới toàn bộ là dữ liệu giả:

```json
{
  "owner_name": "Tên của bạn",
  "generic_profile": "messengerreply",
  "contacts": [
    {"thread_id":"900000001", "slug":"contact-a", "title":"An Demo", "profile":"messenger-an"}
  ]
}
```

Tạo `messenger-an` và chép `profiles/SOUL.md` như README, đặt `platform_toolsets.cli` thành `[]` và chạy thử model. Chỉnh `SOUL.md` riêng nếu muốn. Khởi động lại **cả hai unit** sau khi đổi JSON. Nếu chọn `Mimic`, bot dùng giọng người dùng trong chính chat đó nhưng không tự nhận lời hoặc chốt lịch chưa xác nhận; người vận hành chọn riêng nhãn `[bot]`.

- Nếu chat có biệt danh và nhãn ô soạn khác tên hiển thị, chỉ sau khi xác minh đúng chat mới đặt `nickname_composer: true` cho ID và tiêu đề chính xác. Bot vẫn cần một ô soạn duy nhất và kiểm tra chat 1:1.
- Nếu nhãn người gửi bị rút gọn, sau khi xác minh trực tiếp có thể thêm `sender_aliases: ["An"]` cho đúng ID và tiêu đề. Không dùng alias chung cho người trùng tên. Với hồ sơ Chat khác, khai báo trong `verified_sender_overrides` thay vì `contacts`, ví dụ `[{"thread_id":"900000003","title":"Chat Demo","sender_aliases":["An"]}]`. Override không tạo hồ sơ riêng.
- `coffee_pings: true` là tùy chọn cho một hồ sơ riêng muốn đáp emoji cà phê đứng riêng. Mặc định tắt. Không ảnh hưởng tới lời mời cà phê có nội dung.
- Hindsight **không bắt buộc**. Chỉ bật nếu đã có một dịch vụ local và tự tạo bank riêng cho từng chat: đặt `hindsight_base` là URL loopback trỏ tới collection `/v1/default/banks`, thêm `bank` (ID bank) trong contact tương ứng. Cấu hình ngoài loopback bị từ chối. Bật tùy chọn này có thể lưu đoạn tin đã lọc vào Hindsight; đọc chính sách lưu trữ của dịch vụ trước. Không chia sẻ bank giữa các chat. Bản cơ bản không cần cấu hình này.

## HTTPS riêng qua Tailscale

Chỉ dùng khi hai thiết bị cùng Tailnet và bạn kiểm soát ACL. SSH forwarding trong README là phương án đơn giản hơn.

1. Cài Tailscale theo [tài liệu chính thức](https://tailscale.com/kb/1017/install) và bật HTTPS/MagicDNS theo yêu cầu của [Tailscale Serve](https://tailscale.com/kb/1242/tailscale-serve). Giữ web bind `127.0.0.1`.
2. Chạy `tailscale serve --bg --https=16084 http://127.0.0.1:16082` trên máy chạy web. Xác nhận `tailscale serve status` báo **tailnet only**. Không dùng Funnel hoặc chỉnh firewall để lộ backend.
3. Trong `runtime.env`, đặt `MESSENGER_SETTINGS_TAILNET_HOST` bằng host và port đúng như Serve báo, không có `https://` hay `/`; đặt `MESSENGER_SETTINGS_TAILNET_OWNER` bằng login Tailscale chính xác của người được xem (client cần có danh tính người dùng, không phải máy gắn tag). `chmod 600` file. Restart unit web. Từ thiết bị người dùng đã đăng nhập vào Tailnet mở URL HTTPS và kiểm tra dashboard; máy server gắn tag có thể bị 403 khi tự truy cập. Không tự gửi các header danh tính giả.

## Dữ liệu lưu ở đâu?

- `state/autoreply.sqlite3`: cài đặt, hàng chờ, dấu chống gửi trùng và lịch sử xử lý. Lịch sử hiển thị trong 30 ngày (xóa bản ghi hết hạn khi ghi lượt mới); không phải toàn bộ lịch sử Messenger. Đoạn xem trước và nội dung phản hồi được rút gọn, lọc theo mẫu; không coi bộ lọc là bảo đảm loại bỏ mọi dữ liệu nhạy cảm.
- `state/autoreply.activity.json`: trạng thái trực tiếp và trích đoạn của các lượt đang chờ. Thư mục và file state chỉ dành cho tài khoản Linux chạy ứng dụng.
- Browser profile chứa phiên đăng nhập; không commit, chép sang máy khác, đưa vào ZIP hay gửi cho người khác. Tách backup nhạy cảm khỏi repo. Có thể đổi `MESSENGER_DATA_DIR`, `MESSENGER_CONFIG`, `MESSENGER_BROWSER_PROFILE` và `MESSENGER_HERMES` trong `runtime.env`. Không trỏ sang thư mục production của bản cài khác.

## Chẩn đoán nhanh

| Dấu hiệu | Kiểm tra |
|---|---|
| **Chưa có tín hiệu từ bot** | `systemctl --user status hermes-messenger-watcher` và journal. Kiểm tra session, mạng và inbox; nếu cần đăng nhập, dừng watcher trước khi mở Chromium. |
| Trực tiếp trống | Kiểm tra chế độ, cấu hình thời gian chờ, **Lịch sử** và thử một tin mới. Dashboard không đưa tin cũ đã có lúc khởi động vào hàng chờ. |
| **Chỉ soạn · chưa gửi** | `MESSENGER_LIVE_SEND` chưa bật. Trạng thái này là đúng trong cài đặt thử. |
| **Không soạn được** | Kiểm tra executable Hermes, model/provider và profile; chạy lại bằng dữ liệu giả. Không để model có tool. |
| **Không xác minh được chat** | Xác minh đó là chat 1:1, đúng ID, đúng người gửi. Nếu do biệt danh thì kiểm tra mục hồ sơ riêng; đừng bỏ kiểm tra người nhận. |
| **Một phần / Chưa xác nhận gửi** | Mở đúng chat để đối chiếu. Không gửi lại tự động: browser có thể đã gửi dù chưa đọc lại được. |

```bash
journalctl --user -u hermes-messenger-watcher.service --since '15 minutes ago' --no-pager
journalctl --user -u hermes-messenger-web.service -n 30 --no-pager
```

### Chạy foreground khi phát triển

Dùng state/profile riêng nếu bản production đang chạy. Terminal 1: `env -u PYTHONHOME -u PYTHONPATH .venv/bin/python settings_web.py --port 16083`. Terminal 2: `env -u PYTHONHOME -u PYTHONPATH MESSENGER_LIVE_SEND=0 .venv/bin/python -I run_autoreply.py`. Không mở watcher nếu profile chưa có session, hoặc đang được instance khác nắm giữ.
