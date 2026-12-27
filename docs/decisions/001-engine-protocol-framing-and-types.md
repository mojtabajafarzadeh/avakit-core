# 001: framing و نام‌گذاری پیام‌های Engine Protocol v1

## وضعیت
پذیرفته‌شده (مرحله ۱)

## گزینه‌ها
1. **Length-prefixed JSON + payload باینری** (انتخاب‌شده): `u32 LE header_len` + `u32 LE payload_len` + هدر JSON + payload خام.
2. JSON-line (NDJSON) با base64 برای صوت.
3. gRPC/WebSocket یا IPC محلی.
4. JSON + hex/base64 در یک خط برای همه چیز.

## مزایا و معایب
- گزینه ۱: ساده و قابل پیاده‌سازی با هر زبانی؛ صوت خام بدون کپی/base64؛ هدر خوانا برای دیباگ؛ تطبیق با PLAN §3.2؛ خواندن دقیق اندازه‌ها و اعمال سقف آسان. عیب: باید framing و سقف‌ها را خودمان مراقبت کنیم.
- گزینه ۲: خیلی ساده ولی صوت باید base64 شود (۳۳٪ حجم بیشتر و CPU) و سقف اندازه سخت‌تر است.
- گزینه ۳: پیچیدگی و وابستگی‌های پلتفرمی/شبکه‌ای زیاد؛ ناقض «هسته جدید حتی غیر Rust فقط یک پوشه است» و PLAN.
- گزینه ۴: بدترین کارایی برای صوت streaming و payload 8MB.

## تصمیم
گزینه ۱، مطابق PLAN §3.2:
- frame = `u32 LE header_len` (4 بایت) + `u32 LE payload_len` (4 بایت) + header JSON (UTF-8) + payload.
- `header_len <= 64KB`، `payload_len <= 8MB`.
- typeهای پیام و فیلدها در `docs/protocol.md`.
- نام‌های تکراری حل شد: `audio_in` (host→engine) و `audio_out` (engine→host)؛ تصمیم کاربر در تأیید مرحله ۰: «با audio_in و audio_out موافقم. در مرحله ۱ اعمال کن.» قبلاً هر دو جهت `audio` نام داشتند که در PLAN جدول ۳.۲ آمده بود.
- header فقط کنترلی و کوچک است (≤ 64KB)؛ **متن، `segments` و `lines` در payload به صورت JSON UTF-8** می‌آیند: `text_in` → `{"text": "..."}`؛ `partial` → `{"committed": "...", "provisional": "..."}`؛ `result` → `{"text": "...", "segments": [...], "lines": [...], "meta": {...}}`. صوت هم payload خام PCM f32 LE است. نتیجه > 8MB با چند `result` و فیلدهای `chunk`/`final` تقسیم می‌شود (docs/protocol.md §3.3).
- هر job دقیقاً یک پیام پایانی دارد: `done` | `cancelled` | `error`. لغو job فعال فقط با `cancelled` پاسخ داده می‌شود (نه `done`). اگر job پیش از رسیدن `cancel` تمام شده باشد، پایانی قبلی (`done`/`error`) معتبر است؛ `cancel` برای job تمام‌شده یا ناشناخته بی‌صدا نادیده گرفته می‌شود و فقط روی stderr لاگ می‌شود (اصلاح مرحله ۱؛ `docs/protocol.md` بخش ۴).
- هر هسته در هر زمان یک job فعال دارد؛ channelها bounded هستند (data 256، control 16) و threadهای reader/writer/inference جدا هستند (docs/protocol.md §5).

## دلیل اصلی
این گزینه در PLAN آمده، برای audio streaming کارآمد است، هر زبانی می‌تواند آن را پیاده کند، و با سقف‌های مشخص و state machine روشن قابل تست است.
