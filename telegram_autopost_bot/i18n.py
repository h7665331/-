from __future__ import annotations

TRANSLATIONS: dict[str, dict[str, str]] = {
    "ar": {
        "lang_name": "العربية",
        "menu_title": "أهلاً بك في بوت النشر التلقائي الذكي",
        "compact_btn": "ملخص سريع لكل الحسابات",
        "support_btn": "الدعم الفني والتذاكر",
        "lang_btn": "اللغة: العربية",
        "webapp_btn": "لوحة التحكم (Mini App)",
        "lang_updated": "تم تغيير اللغة إلى العربية ✅",
        "ticket_prompt": "أرسل رسالة مشكلتك أو استفسارك لفتح تذكرة دعم فني:",
        "ticket_created": "تم فتح تذكرة الدعم #{id} بنجاح ✅ سيرد عليك المطور قريباً.",
    },
    "en": {
        "lang_name": "English",
        "menu_title": "Welcome to the Smart Telegram Auto-Poster Bot",
        "compact_btn": "Compact Overview (All Accounts)",
        "support_btn": "Support & Tickets",
        "lang_btn": "Language: English",
        "webapp_btn": "Dashboard (Mini App)",
        "lang_updated": "Language changed to English ✅",
        "ticket_prompt": "Send your issue or question to open a support ticket:",
        "ticket_created": "Support ticket #{id} created ✅ The developer will reply soon.",
    },
    "tr": {
        "lang_name": "Türkçe",
        "menu_title": "Akıllı Telegram Otomatik Gönderi Botuna Hoş Geldiniz",
        "compact_btn": "Hızlı Özet (Tüm Hesaplar)",
        "support_btn": "Destek ve Talepler",
        "lang_btn": "Dil: Türkçe",
        "webapp_btn": "Kontrol Paneli (Mini App)",
        "lang_updated": "Dil Türkçe olarak değiştirildi ✅",
        "ticket_prompt": "Destek talebi açmak için mesajınızı gönderin:",
        "ticket_created": "Destek talebi #{id} oluşturuldu ✅ Geliştirici yakında yanıtlayacak.",
    },
}


def tr(lang: str | None, key: str, **kwargs: object) -> str:
    code = lang if lang in TRANSLATIONS else "ar"
    template = TRANSLATIONS[code].get(key) or TRANSLATIONS["ar"].get(key) or key
    return template.format(**kwargs) if kwargs else template


def next_lang(lang: str | None) -> str:
    order = ["ar", "en", "tr"]
    if lang not in order:
        return "en"
    return order[(order.index(lang) + 1) % len(order)]
