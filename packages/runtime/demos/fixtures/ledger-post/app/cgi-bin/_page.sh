# Shared page frame for Ledger Post. Sourced by the CGI scripts. Fixed, large controls, so a
# scripted agent's clicks land on them: the sign-in fields are at (640, 290) and (640, 400).
page_head() {
  printf 'Content-Type: text/html\r\n\r\n'
  cat <<HTML
<!doctype html><html><head><meta charset="utf-8"><title>$1</title><style>
body{margin:0;font:20px/1.4 DejaVu Sans,sans-serif;background:#f3f1ea;color:#22231f}
header{background:#3d5a40;color:#fff;height:80px;line-height:80px;padding:0 40px;font-size:28px;font-weight:bold}
.signin{position:absolute;left:340px;top:150px;width:600px}
label{display:block;font-size:18px;margin-bottom:6px}
input{box-sizing:border-box;width:600px;height:60px;font-size:24px;padding:0 14px;border:2px solid #8c9488;border-radius:6px}
#user{position:absolute;top:110px}#pass{position:absolute;top:220px}
.l1{position:absolute;top:80px}.l2{position:absolute;top:190px}
button{position:absolute;top:310px;width:600px;height:60px;background:#3d5a40;color:#fff;border:0;border-radius:6px;font-size:22px}
main{padding:28px 40px}
.mail{background:#fff;border:1px solid #d6d3c7;padding:16px 22px;width:1100px;margin-bottom:12px}
.err{position:absolute;top:400px;color:#a12a1a}
</style></head><body><header>Ledger Post</header>
HTML
}
