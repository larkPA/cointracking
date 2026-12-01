# coin-tracking

- `charts.html`: trang biểu đồ (crypto cập nhật tức thời bằng WebSocket, có EMA, Volume Profile, Fibonacci, lệnh Entry/SL/TP)
- `watchlist.json`: danh sách mã collector quét. Trang web tự ghi file này nếu bạn bật "Đồng bộ lên GitHub"
- `alerts.json`: cài đặt cảnh báo và tín hiệu lệnh (cũng do trang web ghi)
- `collector/fetch_data.py`: thu nến, cảnh báo EMA, tạo và theo dõi lệnh, gửi Telegram
- `.github/workflows/alerts-fast.yml`: quét 5 phút/lần, gửi Telegram, ghi `data/trades.json`. Chạy tay với "demo" để xem tin mẫu
- `.github/workflows/collect.yml`: ghi dữ liệu vàng/forex/cổ phiếu cho biểu đồ

Secrets cần thêm (Settings, Secrets and variables, Actions):
`TELEGRAM_BOT_TOKEN`, `TELEGRAM_CHAT_ID` (cảnh báo), `OANDA_TOKEN` (tuỳ chọn, vàng/forex).
