from __future__ import annotations

import logging
from typing import Optional

from aiohttp import web

from config import settings
from database import Database, compute_health_score

logger = logging.getLogger("webapp")

DASHBOARD_HTML = """<!DOCTYPE html>
<html lang="ar" dir="rtl">
<head>
  <meta charset="UTF-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1.0" />
  <title>لوحة التحكم — Telegram Auto-Poster</title>
  <script src="https://telegram.org/js/telegram-web-app.js"></script>
  <style>
    :root {
      --bg: #0f172a;
      --card: #1e293b;
      --text: #f8fafc;
      --muted: #94a3b8;
      --blue: #3b82f6;
      --green: #22c55e;
      --red: #ef4444;
      --amber: #f59e0b;
    }
    * { box-sizing: border-box; font-family: system-ui, -apple-system, sans-serif; }
    body { margin: 0; padding: 16px; background: var(--bg); color: var(--text); }
    h1 { font-size: 1.25rem; margin: 0 0 14px; }
    .grid { display: grid; grid-template-columns: repeat(2, 1fr); gap: 10px; margin-bottom: 16px; }
    .stat { background: var(--card); border-radius: 12px; padding: 12px; border: 1px solid #334155; }
    .stat .val { font-size: 1.4rem; font-weight: 700; }
    .stat .lbl { font-size: 0.78rem; color: var(--muted); }
    .acc { background: var(--card); border-radius: 12px; padding: 14px; margin-bottom: 10px; border: 1px solid #334155; }
    .row { display: flex; justify-content: space-between; align-items: center; gap: 8px; }
    .badge { padding: 3px 8px; border-radius: 999px; font-size: 0.75rem; font-weight: 600; }
    .on { background: rgba(34,197,94,.2); color: var(--green); }
    .off { background: rgba(239,68,68,.2); color: var(--red); }
    .score { color: var(--amber); font-weight: 700; }
    .meta { font-size: 0.8rem; color: var(--muted); margin-top: 6px; }
    button { border: 0; border-radius: 8px; padding: 7px 12px; font-weight: 600; cursor: pointer; color: #fff; }
    .btn-start { background: var(--green); }
    .btn-stop { background: var(--red); }
  </style>
</head>
<body>
  <h1>لوحة تحكم النشر التلقائي</h1>
  <div class="grid" id="stats">
    <div class="stat"><div class="val" id="s-acc">-</div><div class="lbl">الحسابات</div></div>
    <div class="stat"><div class="val" id="s-run">-</div><div class="lbl">النشطة</div></div>
    <div class="stat"><div class="val" id="s-sent">-</div><div class="lbl">رسائل اليوم</div></div>
    <div class="stat"><div class="val" id="s-avg">-</div><div class="lbl">متوسط الصحة</div></div>
  </div>
  <div id="accounts">جاري التحميل...</div>

  <script>
    const tg = window.Telegram?.WebApp;
    if (tg) tg.ready();
    const uid = new URLSearchParams(location.search).get("user_id") || (tg?.initDataUnsafe?.user?.id ?? "");

    async function load() {
      const res = await fetch(`/api/overview?user_id=${uid}`);
      const data = await res.json();
      document.getElementById("s-acc").textContent = data.total_accounts;
      document.getElementById("s-run").textContent = data.running_accounts;
      document.getElementById("s-sent").textContent = data.today_sent;
      document.getElementById("s-avg").textContent = data.avg_health + "/100";

      const box = document.getElementById("accounts");
      if (!data.accounts.length) {
        box.innerHTML = "<div class='acc'>لا توجد حسابات مربوطة.</div>";
        return;
      }
      box.innerHTML = data.accounts.map(a => `
        <div class="acc">
          <div class="row">
            <div>
              <strong>${a.first_name || "حساب"}</strong>
              <span class="badge ${a.is_running ? 'on' : 'off'}">${a.is_running ? 'نشط' : 'متوقف'}</span>
            </div>
            <button class="${a.is_running ? 'btn-stop' : 'btn-start'}" onclick="toggle(${a.id}, ${a.is_running ? 0 : 1})">
              ${a.is_running ? 'إيقاف' : 'تشغيل'}
            </button>
          </div>
          <div class="meta">
            +${a.phone || '-'} | اليوم: ${a.today_sent} رسالة | الصحة: <span class="score">${a.health_score}/100</span>
          </div>
          <div class="meta">الجهاز: ${a.device_model || '-'}</div>
        </div>
      `).join("");
    }

    async function toggle(accId, run) {
      await fetch(`/api/toggle`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ user_id: Number(uid), account_id: accId, run: Boolean(run) })
      });
      load();
    }
    load();
  </script>
</body>
</html>
"""


class MiniAppServer:
    def __init__(self, db: Database, worker) -> None:
        self.db = db
        self.worker = worker
        self._runner: Optional[web.AppRunner] = None

    async def handle_index(self, _request: web.Request) -> web.Response:
        return web.Response(text=DASHBOARD_HTML, content_type="text/html")

    async def handle_overview(self, request: web.Request) -> web.Response:
        raw_uid = request.query.get("user_id", "").strip()
        if not raw_uid.isdigit():
            return web.json_response({"error": "invalid user_id"}, status=400)
        uid = int(raw_uid)
        accounts = await self.db.list_user_accounts(uid)
        items = []
        total_sent = 0
        scores = []
        running = 0
        for acc in accounts:
            st = await self.db.get_today_stats(acc["id"])
            score = compute_health_score(acc, st)
            total_sent += int(st.get("sent_count") or 0)
            scores.append(score)
            if acc["is_running"]:
                running += 1
            items.append(
                {
                    "id": acc["id"],
                    "first_name": acc.get("first_name") or "",
                    "phone": acc.get("phone") or "",
                    "is_running": bool(acc["is_running"]),
                    "today_sent": int(st.get("sent_count") or 0),
                    "health_score": score,
                    "device_model": acc.get("device_model") or "",
                }
            )
        avg = int(sum(scores) / len(scores)) if scores else 100
        return web.json_response(
            {
                "total_accounts": len(accounts),
                "running_accounts": running,
                "today_sent": total_sent,
                "avg_health": avg,
                "accounts": items,
            }
        )

    async def handle_toggle(self, request: web.Request) -> web.Response:
        try:
            body = await request.json()
            uid = int(body["user_id"])
            acc_id = int(body["account_id"])
            run = bool(body["run"])
        except Exception:
            return web.json_response({"error": "bad payload"}, status=400)
        acc = await self.db.get_account(acc_id, uid)
        if not acc:
            return web.json_response({"error": "not found"}, status=404)
        if run:
            await self.worker.start_account(acc_id)
        else:
            await self.worker.stop_account(acc_id)
        return web.json_response({"ok": True})

    async def start(self) -> None:
        app = web.Application()
        app.router.add_get("/", self.handle_index)
        app.router.add_get("/api/overview", self.handle_overview)
        app.router.add_post("/api/toggle", self.handle_toggle)
        self._runner = web.AppRunner(app)
        await self._runner.setup()
        site = web.TCPSite(self._runner, settings.webapp_host, settings.webapp_port)
        await site.start()
        logger.info("Mini App server running on http://%s:%s", settings.webapp_host, settings.webapp_port)

    async def stop(self) -> None:
        if self._runner:
            await self._runner.cleanup()
            self._runner = None
