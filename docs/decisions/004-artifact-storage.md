# 004: ذخیره Artifactها و گردش داده بین بخش‌ها

## وضعیت
پذیرفته‌شده (مرحله ۱)

## گزینه‌ها
1. **جدول SQLite طبق PLAN §3.3 + فایل‌های خروجی روی دیسک** (انتخاب‌شده).
2. همه داده (شامل بایت صوت/تصویر) داخل SQLite به صورت BLOB.
3. فایل‌های خالی روی دیسک + metadata در JSON filesystem.
4. هر بخش خروجی خودش را جدا نگه دارد و تبادل مستقیم با IPC بین هسته‌ها انجام شود.

## مزایا و معایب
- گزینه ۱: ساختار PLAN؛ query و نمایش Library، زنجیره `parent_id`، و meta_json قابل گسترش؛ فایل‌های حجیم در BLOB دیتابیس نیستند؛ backup/حذف ساده. عیب: باید consistency بین ردیف و فایل مدیریت شود (نوشتن اتمیک + حذف هم‌زمان).
- گزینه ۲: یکپارچه ولی SQLite برای فایل‌های چندصد MB صوت/PDF مناسب نیست؛ حافظه و زمان write زیاد.
- گزینه ۳: ساده ولی query، تاریخچه، parent chain و جستجو سخت می‌شود؛ PLAN جدول SQLite خواسته است.
- گزینه ۴: ناقض قانون ۴ (بخش‌ها فقط با Artifact تبادل کنند) و قانون «افزودن هسته نباید کد host را تغییر دهد»؛ هر بخش باید همه formatهای بخش‌های دیگر را بشناسد.

## تصمیم
گزینه ۱. جدول دقیق:
```sql
CREATE TABLE artifacts(
  id TEXT PRIMARY KEY, kind TEXT CHECK(kind IN('audio','text','image','pdf')),
  path TEXT, text TEXT, meta_json TEXT NOT NULL,
  parent_id TEXT REFERENCES artifacts(id), engine_id TEXT, created_at INTEGER NOT NULL);
```
- `kind` دقیقاً یکی از چهار مقدار `audio`, `text`, `image`, `pdf` است (نوع جدید لازم نیست؛ مطابق تصمیم کاربر).
- فایل‌های باینری در `~/.local/share/avakit/artifacts/<id>.<ext>` (یا `$XDG_DATA_HOME/avakit/artifacts/...`) ذخیره می‌شوند؛ `path` اشاره‌گر نسبی/مطلق آن است.
- `meta_json` حداقل شامل `mime`, `duration_ms`, `sample_rate`, `channels`, `language`, `engine_id`, `model_id`, `params`, و در صورت وجود `segments` یا `lines`.
- هر خروجی job یک Artifact می‌سازد؛ «ارسال به…» یک job جدید با Artifact منبع می‌سازد که Artifact خروجی آن `parent_id` = id منبع دارد.
- Pipeline هر گام را به صورت Artifact ثبت می‌کند؛ خطا در گام بعدی Artifactهای قبلی را حذف نمی‌کند.
