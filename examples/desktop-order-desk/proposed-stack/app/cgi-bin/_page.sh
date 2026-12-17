# Shared page frame for the stand-in order desk. Sourced by the CGI scripts.
page_head() {
  printf 'Content-Type: text/html\r\n\r\n'
  cat <<HTML
<!doctype html><html><head><meta charset="utf-8"><title>$1</title><style>
body{margin:0;font:20px/1.4 DejaVu Sans,sans-serif;background:#f4f5f7;color:#1d2330}
header{background:#1f3a5f;color:#fff;padding:18px 40px;font-size:26px;font-weight:bold}
main{padding:28px 40px}
table{border-collapse:collapse;width:1100px;background:#fff}
td,th{border:1px solid #d5d9e0;padding:12px 16px;text-align:left}
.badge{padding:4px 12px;border-radius:12px;font-size:17px}
.wait{background:#fde7c2;color:#7a4b00}.done{background:#cdeccf;color:#1e5b24}
a.btn,button{display:inline-block;background:#2563eb;color:#fff;border:0;border-radius:8px;
 padding:12px 24px;font-size:20px;text-decoration:none;cursor:pointer}
input{font-size:22px;padding:10px 12px;width:420px;border:2px solid #9aa3b2;border-radius:6px}
.box{background:#fff;border:1px solid #d5d9e0;padding:20px 28px;width:1040px;margin-bottom:22px}
</style></head><body><header>Order desk</header><main>
HTML
}
status_of() { grep -q "^$1 " /data/shipped 2>/dev/null && echo shipped || echo "awaiting shipment"; }
rows() {
  cat <<ROWS
7191|Asha Rao|Bengaluru|2 x Desk lamp
7192|Lena Fischer|Hamburg|1 x Office chair
7193|Tomas Silva|Lisbon|3 x Monitor arm
ROWS
}
