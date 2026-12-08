"""User-facing text for Save Restricted (Malay, plain text unless noted)."""

UNAVAILABLE = "⚠️ Ciri Save Restricted tidak tersedia buat masa ini (pangkalan data belum dikonfigurasi)."
PRIVATE_ONLY = "Perintah ini hanya boleh digunakan dalam DM bot."

HELP_SECTION = """💾 Save Restricted (akaun Telegram anda sendiri)

Pengguna yang dibenarkan boleh log masuk akaun Telegram sendiri. Selepas itu, pautan t.me yang anda hantar diambil melalui akaun anda, termasuk post daripada channel/group yang menyekat simpanan (Restrict Saving Content) jika akaun anda boleh melihatnya.

/userlogin — log masuk akaun Telegram anda (DM sahaja)
/userlogout — log keluar dan padam sesi
/cancel — batal log masuk atau tugasan Save Restricted yang sedang berjalan
/settings — tetapan Save Restricted
/commands — senarai perintah Save Restricted
/setchat <chat_id> | clear — hantar salinan ke chat lain
/set_caption <teks> — kapsyen tersuai ({filename}, {size})
/see_caption, /del_caption
/set_thumb (balas foto), /view_thumb, /del_thumb, /thumb_mode
/set_del_word <perkataan…>, /rem_del_word <perkataan…>
/set_repl_word <asal> <ganti>, /rem_repl_word <asal>

Pautan: https://t.me/nama/123, https://t.me/c/123456/789, https://t.me/b/namabot/12, julat 100-120.
Tanpa /userlogin, pautan diproses seperti biasa oleh Amoii."""

START_NOTE = "💾 Save Restricted: /userlogin untuk ambil post melalui akaun anda sendiri. Lihat /help."

OWNER_ONLY = "Hanya pemilik boleh guna perintah ini."

LOGIN_ALREADY = "✅ Anda sudah log masuk. Guna /userlogout dahulu jika mahu tukar akaun."
LOGIN_START = (
    "🔐 Log masuk akaun Telegram (Save Restricted)\n\n"
    "Langkah: 🟢 Nombor telefon → 🔵 Kod → 🔵 Kata laluan\n\n"
    "Hantar nombor telefon dengan kod negara, contoh: +60123456789\n"
    "Tekan ❌ Cancel atau /cancel untuk batal."
)
LOGIN_BAD_PHONE = "❌ Nombor tidak sah. Contoh: +60123456789"
LOGIN_CODE_SENT = (
    "📩 Kod log masuk telah dihantar ke aplikasi Telegram anda.\n\n"
    "Langkah: ✅ Nombor telefon → 🟢 Kod → 🔵 Kata laluan\n\n"
    "Hantar kod DENGAN JARAK antara digit, contoh: 1 2 3 4 5\n"
    "(Telegram membatalkan kod yang dihantar tanpa jarak.)"
)
LOGIN_CODE_INVALID = "❌ Kod salah. Cuba lagi (dengan jarak, contoh: 1 2 3 4 5)."
LOGIN_CODE_EXPIRED = "⏰ Kod telah tamat tempoh. Mula semula dengan /userlogin."
LOGIN_NEED_PASSWORD = (
    "🔐 Pengesahan dua langkah aktif.\n\n"
    "Langkah: ✅ Nombor telefon → ✅ Kod → 🟢 Kata laluan\n\n"
    "Hantar kata laluan akaun anda. Mesej anda akan dipadam selepas dibaca."
)
LOGIN_BAD_PASSWORD = "❌ Kata laluan salah. Cuba lagi."
LOGIN_OK = "🎉 Log masuk berjaya. Sesi disimpan secara tersulit. Hantar pautan t.me untuk mula."
LOGIN_CANCELLED = "❌ Log masuk dibatalkan."
LOGIN_FAILED = "❌ Log masuk gagal."
LOGIN_NOT_CONFIGURED = "⚠️ TELEGRAM_API_ID / TELEGRAM_API_HASH belum ditetapkan pada bot."
LOGOUT_OK = "✅ Log keluar. Sesi Save Restricted anda telah dipadam."
LOGOUT_NONE = "Anda belum log masuk (/userlogin)."

TASK_BUSY = "⚠️ Satu tugasan sedang berjalan. Tunggu sehingga siap atau taip /cancel."
QUEUED = "⏳ Dalam giliran: {n} tugasan lain sedang berjalan. Akan bermula sebentar lagi (/cancel untuk batal)."
TASK_CANCELLED = "❌ Tugasan dibatalkan."
SESSION_EXPIRED = "❌ Sesi akaun tidak sah atau tamat. Sila /userlogout dan /userlogin semula."
NOT_FOUND = "❌ Post {ref} tidak dijumpai atau akaun anda tiada akses."
TOO_LARGE = "❌ Fail terlalu besar untuk dimuat turun."
UPLOAD_FAILED = "⚠️ Gagal hantar fail."
DONE_RANGE = "✅ Selesai: {ok} dihantar, {fail} gagal/tiada."

COMMANDS_TXT = HELP_SECTION
