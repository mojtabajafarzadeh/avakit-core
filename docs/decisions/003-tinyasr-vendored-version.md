# 003: نسخه tinyasr (vendor VoxaLocal commit 8d642644)

## وضعیت
پذیرفته‌شده (تصمیم کاربر در تأیید مرحله ۰)

## گزینه‌ها
1. **vendor از VoxaLocal (commit `8d642644def2aa88ed47908db3bb71163f25b207`)** — بر پایه `dkaraush/tinyasr` commit `42d8e11e13653f73c99978521de1c5dd145d0332` با پچ‌های محلی.
2. commit `42d8e11` دقیقاً بدون پچ.
3. crate crates.io `tinyasr 0.1.0` (version=9، دارای `lid`, `tinypar`, `zapformer`، API قدیمی چندزبانه).
4. HEAD فعلی `dkaraush/tinyasr` (`39021c53...`, version=10، API تک‌زبانه: `Session::new(&Models, lang: &str, opt) -> Result<...>`، `Transcription::new(&Models, lang: &str, beam: usize) -> Result<...>`، `Event::Replace` اضافه).

## مزایا و معایب
- گزینه ۱: با PLAN هم‌خوان است؛ API چندزبانه (`&["fa","en"]`, `start_lang`) که PLAN به آن نیاز دارد؛ دکمه `inspect_tzf_metadata`/`TzfMetadata` برای Model Manager؛ همه کد در خود ریپو و قابل pin؛ تست‌شده در VoxaLocal. عیب: نسخه‌ای پچ‌شده از upstream نیست و باید پچ‌ها مستند شوند.
- گزینه ۲: خالص‌تر ولی `inspect_tzf_metadata` و TZF5 ندارد؛ VoxaLocal به آن نیاز دارد و PLAN از آن استفاده می‌کند.
- گزینه ۳: جدیدتر است ولی API چندزبانه ندارد (تغییر در crates.io 0.1.0؟ در واقع crate 0.1.0 هنوز چندزبانه است اما `version()=9` و کدهای اضافه دارد).
- گزینه ۴: آخرین کد ولی API چندزبانه حذف شده («disallow passing multiple or none languages to tinyasr, forces to detect via tinylid»)؛ PLAN بر اساس API چندزبانه نوشته شده.

## تصمیم
گزینه ۱: کپی `vendor/tinyasr` از VoxaLocal commit `8d642644` با مجوز GPL-3.0-or-later. پچ‌های محلی نسبت به `42d8e11`:
- `src/lib.rs`: `pub use model::{inspect_tzf_metadata, TzfMetadata};`؛ `version()` = `5` (به جای `4`) و توضیح TZF5؛
- `src/model.rs`: افزودن `TzfMetadata` و `inspect_tzf_metadata`، پشتیبانی TZF5 (`b"TZF5"`)، منطق `first_block_all`/`first` در `file_langs`؛
- `src/compat.rs`: افزودن `roundf`/`Round` برای `no_std`.

سایر فایل‌ها (فایل‌به‌فایل با `42d8e11` مقایسه شد: `fbank.rs`, `ffi.rs`, `file.rs`, `kernels.rs`, `no_std_runtime.rs`, `onnx.rs`, `par.rs`, `pool.rs`, `session.rs`, `text.rs`, `vad.rs`) یکسان است.

API رسمی مورد استفاده:
- `tinyasr::Models::load(Files { asr: &[u8], vad: &[u8] }) -> Result<Models, &'static str>`
- `Models::set_threads(&mut self, threads: usize)`
- `Models::langs(&self) -> Vec<&str>`
- `Session::new(&Models, &[&str], Options { start_lang, clock, decode_rtf, beam }) -> Session`
- `Transcription::new(&Models, &[f32], &[&str], beam: usize) -> Transcription` (پارامتر چهارم **beam** است، نه threads؛ threads با `Models::set_threads` تنظیم می‌شود)
- `Event::{Commit(Vec<Word>), Partial{open, tail}, Language(String), Eou{at, p}}`
- `SAMPLE_RATE = 16_000`, `DEFAULT_BEAM = 4`, `version() = 5`.

به HEAD ارتقا داده نمی‌شود مگر با تصمیم جدید کاربر.
