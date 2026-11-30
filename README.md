# coin-tracking

- `charts.html`: trang biểu đồ (crypto và vàng cập nhật tức thời bằng WebSocket)
- `watchlist.json`: danh sách mã collector quét (dùng nút "Sao chép watchlist.json" trên trang để lấy bản mới)
- `collector/fetch_data.py`: thu nến, tính EMA, gửi cảnh báo Telegram
- `.github/workflows/alerts-fast.yml`: crypto + vàng, 5 phút/lần, chỉ cảnh báo
- `.github/workflows/collect.yml`: forex, cổ phiếu Mỹ/VN, ghi `data/*.json` và cảnh báo

Secrets cần thêm (Settings, Secrets and variables, Actions):
`TELEGRAM_BOT_TOKEN`, `TELEGRAM_CHAT_ID` (cảnh báo), `OANDA_TOKEN` (tuỳ chọn, forex).
