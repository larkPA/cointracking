# coin-tracking

- `charts.html`: trang biểu đồ. Tab: các loại tài sản, Lệnh, Chiến lược (bộ lọc + backtest), Cài đặt
- `watchlist.json`: danh sách mã bot quét (trang web tự ghi nếu bật "Đồng bộ lên GitHub")
- `alerts.json`: cảnh báo, bộ lọc yếu tố vào lệnh, SL/TP (cũng do trang web ghi)
- `collector/fetch_data.py`: thu nến, cảnh báo EMA, tạo và theo dõi lệnh, gửi Telegram
- `.github/workflows/alerts-fast.yml`: quét sau mỗi nến 5 phút đóng (phút 01, 06, 11...), gửi Telegram, ghi `data/trades.json`
- `.github/workflows/collect.yml`: ghi dữ liệu vàng/forex/cổ phiếu cho biểu đồ

Secrets (Settings, Secrets and variables, Actions): `TELEGRAM_BOT_TOKEN`, `TELEGRAM_CHAT_ID`, `OANDA_TOKEN` (tuỳ chọn).
