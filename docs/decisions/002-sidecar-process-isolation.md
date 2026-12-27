# 002: ایزولاسیون هر هسته در پروسه جدا (sidecar)

## وضعیت
پذیرفته‌شده (مرحله ۱)

## گزینه‌ها
1. **هر هسته یک پروسه جدا** (انتخاب‌شده) — host فقط پروسه را spawn و با stdio صحبت می‌کند.
2. لینک کردن همه کتابخانه‌ها (sherpa-onnx، ort، tinyasr، pokka-core) در یک باینری host.
3. هسته‌ها به صورت dylib/dll بارگذاری پویا.
4. سرویس‌های جدا روی localhost.

## مزایا و معایب
- گزینه ۱: crash هر مدل برنامه را نمی‌بندد؛ تداخل ONNX Runtimeهای static-link (sherpa-onnx و ort) ندارد؛ هسته جدید فقط یک پوشه است؛ می‌توان هسته را جداگانه kill/restart کرد و هسته بیکار را unload کرد؛ امکان هسته غیر Rust. عیب: overhead پیکربندی stdin/stdout و مدیریت چرخه عمر پروسه.
- گزینه ۲: ساده‌ترین فراخوانی ولی ریسک conflict رابط‌های C++ ONNX Runtime شِرپا و ORT و اندازه باینری؛ crash یکی همه را می‌کشد؛ افزودن هسته نیاز به rebuild دارد.
- گزینه ۳: هنوز در یک فضای آدرس‌اند؛ تداخل symbolها باقی است؛ نیاز به versioning ABI دارد.
- گزینه ۴: پیچیدگی پورت و امنیت بیشتر از نیاز این اپ آفلاین است؛ چرخه عمر و نصب سخت‌تر است.

## تصمیم
گزینه ۱. Host پایتون (FastAPI + WebSocket + SQLite) هیچ کتابخانه inference را link یا import نمی‌کند (قانون ۱ AGENTS.md). Supervisor وظیفه spawn (با `start_new_session=True`)، hello، timeout، restart خودکار یک‌بار، kill با `os.killpg` روی process group برای جلوگیری از پروسه یتیم، و unload هسته بیکار پس از ۵ دقیقه را دارد.
