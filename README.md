<div dir="rtl" style="text-align: right; direction: rtl;">

# پل تماس و پیامک سیم‌کارت به آیفون و تلفن‌های تحت شبکه — آرانیک

این مخزن یک پیاده‌سازی تمیز، امن و آماده انتشار برای اتصال **سیم‌کارت یک گوشی اندرویدی بدون دسترسی روت** به اپلیکیشن **لین‌فون** روی آیفون و **تلفن‌های رومیزی تحت شبکه** است. تماس صوتی از طریق پروفایل بلوتوث هندزفری، ارسال و دریافت پیامک از طریق پروفایل دسترسی به پیام‌های بلوتوث و ثبت تماس‌های بی‌پاسخ از طریق پروفایل دفترچه تماس بلوتوث انجام می‌شود.

تمام فایل‌های این مخزن به‌صورت کامل پاک‌سازی شده‌اند و هیچ آدرس اینترنتی واقعی، دامنه شخصی، رمز عبور، کلید خصوصی یا اطلاعات پیامکی در آن وجود ندارد.

---

## جدول پرش سریع — انتخاب مسیر شروع

| مسیر | مناسب برای چه کسانی است؟ | نقطه شروع |
| :--- | :--- | :--- |
| **مسیر اول: راه‌اندازی کامل گیت‌وی و سرور ابری** | کسانی که گوشی اندرویدی و رایانه لینوکسی در منزل دارند و می‌خواهند تمام پل صوتی و پیامکی را کامل راه‌اندازی کنند. | بخش «شروع سریع گام‌به‌گام» همین صفحه |
| **مسیر دوم: اتصال آیفون و تلفن‌های رومیزی تحت شبکه** | کسانی که سرور و گیت‌وی را آماده دارند و می‌خواهند آیفون یا گوشی‌های رومیزی مثل یالینک و گرنداستریم را متصل کنند. | [راهنمای آیفون و تلفن‌های تحت شبکه](docs/IPHONE_AND_SIP_PHONES_FA.md) |
| **مسیر سوم: راه‌اندازی با کمک هوش مصنوعی** | کسانی که می‌خواهند پرامپت آماده را در **آراوایب** یا هر دستیار برنامه‌نویسی هوش مصنوعی کپی کنند تا مرحله‌به‌مرحله پیش بروند. | [پرامپت آماده راه‌اندازی فارسی](PROMPT_SETUP_FA.md) |

> برای رفع خطاهای متداول مانند قطع تماس پس از سه دقیقه، پیامک تکراری، بیدار نشدن آیفون در حالت قفل یا جفت‌سازی مجدد بلوتوث، به [راهنمای عیب‌یابی](docs/TROUBLESHOOTING_FA.md) مراجعه کنید.

---

## پیش‌نیازها

| بخش | مشخصات پیشنهادی |
| :--- | :--- |
| گوشی میزبان سیم‌کارت | یک گوشی اندرویدی دارای بلوتوث سازگار با پروفایل‌های تماس هندزفری، دسترسی پیام و دفترچه تماس، متصل به شارژر دائمی |
| گیت‌وی لینوکس خانگی | رایانه یا لپ‌تاپ اوبونتو با پردازنده ۶۴ بیتی، آداپتور بلوتوث سازگار، داکر، وایرگارد و پایتون ۳ |
| سرور ابری | سرور مجازی لینوکس ۶۴ بیتی دارای آدرس ثابت عمومی، دسترسی مدیریتی، داکر، وایرگارد و گواهی معتبر امنیت لایه انتقال |
| دامنه اینترنتی | یک زیردامنه که به آدرس سرور ابری اشاره کند |
| کلاینت نهایی | آیفون با اپلیکیشن لین‌فون و یک حساب رایگان لین‌فون برای دریافت اعلان فوری در حالت قفل، یا تلفن رومیزی سازگار |

---

## معماری سیستم

در این معماری، هیچ‌کدام از رابط‌های داخلی مدیریت و پیامک روی اینترنت عمومی باز نمی‌شوند. ارتباط بین گیت‌وی خانگی و سرور ابری فقط از طریق تونل رمزنگاری‌شده وایرگارد برقرار می‌شود و گوشی آیفون با رمزنگاری دوگانه سیگنال و صوت به سرور ابری متصل می‌گردد.

<div dir="ltr" style="text-align: left; direction: ltr;">

```text
Mobile Carrier / SIM
        |
        v
Android Phone (No Root / No ADB)
  - HFP   : Voice Calls
  - MAP   : Inbound & Outbound SMS
  - PBAP  : Missed-Call History
        |
   [Bluetooth]
        |
        v
Home Linux Gateway (Docker + systemd)
  - asterisk-mobile (chan_mobile + BlueZ)
  - voip-sms-gateway (HTTP API on 10.77.60.2:8766)
  - voip-gateway-ensure.timer (safe watchdog)
        |
 [WireGuard Tunnel: wg-voip]
 [10.77.60.2 <---> 10.77.60.1]
        |
        v
Cloud VPS (Docker + systemd)
  - voip-cloud-sip (Asterisk PJSIP, TLS 5061, SDES-SRTP 11000-11100)
  - voip-sms-cloud (FastAGI 127.0.0.1:4573, AMI 127.0.0.1:5038)
        |
 [TLS 5061 + SDES-SRTP]
        |
        +---> Linphone iOS (Account 2001: outbound calls & SMS)
        +---> Free Linphone Push Route (locked-screen wakeup & copies)
        +---> Secondary / Desk SIP Phone (Account 2002)
```

</div>

نمودار جریان ارتباط اجزا:

<div dir="ltr" style="text-align: left; direction: ltr;">

```mermaid
flowchart LR
    SIM["SIM / Mobile Network"] <--> AND["Android Phone (No Root)"]
    AND <-->|"Bluetooth HFP / MAP / PBAP"| GW["Home Linux Gateway"]
    GW <-->|"WireGuard wg-voip (10.77.60.2 - 10.77.60.1)"| VPS["Cloud VPS (Asterisk PJSIP + SMS Worker)"]
    VPS <-->|"TLS 5061 + SDES-SRTP"| ACC1["iPhone Account 2001 (Outbound & SMS)"]
    VPS -->|"TLS 5063 Outbound Push"| PUSH["Linphone Push Service (APNs)"]
    PUSH --> IPH["iPhone Locked-Screen Ring & Alerts"]
    VPS <-->|"TLS 5061 + SDES-SRTP"| ACC2["Desk Phone / Secondary Account 2002"]
```

</div>

---

## ساختار مخزن

| مسیر | نقش |
| :--- | :--- |
| `cloud/` | فایل‌های داکر و قالب‌های تنظیمات استریسک سرور ابری شامل رمزنگاری صوت، بوق انتظار و الگوی ضدتکرار پیامک |
| `gateway/` | فایل‌های داکر، اسکریپت راه‌اندازی بلوتوث و استریسک، و تایمر بازیابی امن گیت‌وی خانگی |
| `network/` | قالب‌های پیکربندی تونل خصوصی وایرگارد بین گیت‌وی و سرور ابری |
| `sms/` | سرویس‌های پایتون سرور و گیت‌وی، ماژول‌های پیامک و تماس بی‌پاسخ، فایل‌های سیستمی و تست‌های واحد |
| `docs/` | راهنمای اتصال آیفون و تلفن‌های رومیزی و راهنمای جامع عیب‌یابی |
| `PROMPT_SETUP_FA.md` | پرامپت کامل فارسی برای راه‌اندازی گام‌به‌گام توسط هوش مصنوعی |
| `LICENSE` | مجوز متن‌باز آرانیک |

---

## شروع سریع گام‌به‌گام

### گام ۱: ساخت تونل خصوصی وایرگارد

روی سرور ابری و گیت‌وی خانگی ابزار وایرگارد را نصب کنید، جفت کلید مستقل برای هر میزبان بسازید و فایل‌های قالب زیر را تکمیل و در مسیر سیستم قرار دهید.

| میزبان | فایل قالب در مخزن | مسیر نصب روی سرور |
| :--- | :--- | :--- |
| سرور ابری | `network/cloud-wg-voip.conf.example` | `/etc/wireguard/wg-voip.conf` |
| گیت‌وی خانگی | `network/gateway-wg-voip.conf.example` | `/etc/wireguard/wg-voip.conf` |

پس از قرار دادن کلیدها و جایگزینی آدرس سرور ابری، سرویس تونل را روی هر دو میزبان فعال کنید:

<div dir="ltr" style="text-align: left; direction: ltr;">

```bash
sudo chmod 600 /etc/wireguard/wg-voip.conf
sudo systemctl enable --now wg-quick@wg-voip
sudo wg show wg-voip
```

</div>

### گام ۲: جفت‌سازی بلوتوث و راه‌اندازی گیت‌وی خانگی

ابتدا گوشی اندرویدی را فقط یک بار روی سیستم میزبان جفت و قابل اعتماد کنید تا فایل پیوند پایدار ساخته شود. سپس سرویس بلوتوث دسکتاپ میزبان را متوقف و غیرفعال کنید تا کانتینر گیت‌وی مالک انحصاری آداپتور بلوتوث شود.

<div dir="ltr" style="text-align: left; direction: ltr;">

```bash
# Pair once on the Linux host (keep Bluetooth visible on the phone):
bluetoothctl
# power on -> agent KeyboardDisplay -> default-agent -> scan on
# pair XX:XX:XX:XX:XX:XX -> trust XX:XX:XX:XX:XX:XX -> scan off -> quit

# Hand adapter ownership to the container:
sudo systemctl disable --now bluetooth
```

</div>

فایل‌های `gateway/chan_mobile.conf.example` و `gateway/sip.conf.example` را به `chan_mobile.conf` و `sip.conf` کپی کنید، آدرس‌های بلوتوث و رمزهای یکتا را قرار دهید و کانتینر را بسازید و اجرا کنید:

<div dir="ltr" style="text-align: left; direction: ltr;">

```bash
cd gateway
cp chan_mobile.conf.example chan_mobile.conf
cp sip.conf.example sip.conf
# Edit chan_mobile.conf and sip.conf privately before building.
sudo docker compose up -d --build
sudo docker exec asterisk-mobile asterisk -rx 'mobile show devices'
```

</div>

همچنین می‌توانید فایل `gateway/voip-gateway-ensure.sh` را در مسیر زیر نصب کرده و سرویس و تایمر آن را فعال کنید تا بدون قطع تماس فعال، سلامت سرویس‌ها بررسی شود:

<div dir="ltr" style="text-align: left; direction: ltr;">

```bash
sudo install -m 0755 gateway/voip-gateway-ensure.sh /usr/local/sbin/voip-gateway-ensure
sudo install -m 0644 gateway/voip-gateway-ensure.service /etc/systemd/system/
sudo install -m 0644 gateway/voip-gateway-ensure.timer /etc/systemd/system/
sudo systemctl daemon-reload
sudo systemctl enable --now voip-gateway-ensure.timer
```

</div>

### گام ۳: راه‌اندازی سرور ابری

فایل‌های قالب پوشه `cloud/config/` را بدون پسوند نمونه کپی کنید و مقادیر `YOUR_CLOUD_IP`، `voip.yourdomain.com`، `YOUR_LINPHONE_USERNAME` و رمزهای قوی را تنظیم کنید. گواهی معتبر امنیت لایه انتقال، کلید خصوصی و زنجیره مرجع را در مسیر `cloud/config/tls/` قرار دهید.

| فایل قالب | فایل نهایی |
| :--- | :--- |
| `cloud/config/pjsip.conf.example` | `cloud/config/pjsip.conf` |
| `cloud/config/pjsip-linphone-push.conf.example` | `cloud/config/pjsip-linphone-push.conf` |
| `cloud/config/pjsip-secrets.conf.example` | `cloud/config/pjsip-secrets.conf` |
| `cloud/config/manager.conf.example` | `cloud/config/manager.conf` |
| `cloud/config/manager-secrets.conf.example` | `cloud/config/manager-secrets.conf` |

پس از آماده‌سازی فایل‌ها، سرویس سرور ابری را اجرا کنید:

<div dir="ltr" style="text-align: left; direction: ltr;">

```bash
cd cloud
docker compose -p voip-bridge up -d --build
docker exec voip-cloud-sip asterisk -rx 'pjsip show transports'
docker exec voip-cloud-sip asterisk -rx 'pjsip show contacts'
```

</div>

### گام ۴: راه‌اندازی سرویس پیامک و تماس بی‌پاسخ

فایل‌های پایتون پوشه `sms/` را در مسیر `/opt/voip-sms/` روی هر دو میزبان کپی کنید. در `sms/map_transport.py` و `sms/pbap_transport.py` آدرس بلوتوث گوشی را جایگزین کنید.

| میزبان | فایل پیکربندی خصوصی | سرویس سیستمی |
| :--- | :--- | :--- |
| سرور ابری | `/etc/voip-sms-cloud.json` | `sms/voip-sms-cloud.service` |
| گیت‌وی خانگی | `/etc/voip-sms-gateway.json` | `sms/voip-sms-gateway.service` |

برای اجرای تست‌های واحد آفلاین پیامک و بررسی درستی صف، ضدتکرار و مسیریابی اعلان‌ها:

<div dir="ltr" style="text-align: left; direction: ltr;">

```bash
python3 -B -m unittest discover -s sms -p 'test_*.py'
```

</div>

### گام ۵: اتصال آیفون یا تلفن رومیزی

برای تنظیم دقیق دو حساب در لین‌فون آیفون، فعال‌سازی اعلان قفل صفحه و تنظیم تلفن‌های رومیزی تحت شبکه، به [راهنمای آیفون و تلفن‌های تحت شبکه](docs/IPHONE_AND_SIP_PHONES_FA.md) مراجعه کنید.

---

## چک‌لیست امنیتی پیش از استفاده عملیاتی

- هرگز فایل‌های واقعی رمزها، کلیدهای وایرگارد، گواهی‌های خصوصی، دیتابیس‌های پیامک یا ایمیج داکر حاوی پیکربندی خصوصی گیت‌وی را در مخزن عمومی منتشر نکنید.
- پورت‌های داخلی شامل رابط مدیریت استریسک روی آدرس محلی ۵۰۳۸، رابط پردازش پیامک روی آدرس محلی ۴۵۷۳، رابط ارتباطی پیامک گیت‌وی روی پورت خصوصی ۸۷۶۶ و ارتباط صوتی بدون رمز ۵۰۶۰ را فقط در حلقه محلی یا تونل وایرگارد محدود نگه دارید.
- برای رفع خطاهای تماس، رمزنگاری سیگنال و رمزنگاری صوت را غیرفعال نکنید و حساب ساده بدون رمز روی اینترنت عمومی باز نکنید.
- برای هر دستگاه کلاینت که از وایرگارد استفاده می‌کند، یک کلید و آدرس مجزا بسازید؛ استفاده هم‌زمان از یک پروفایل روی دو دستگاه باعث ناپایداری صدا می‌شود.
- اگر وضعیت ارسال یک پیامک نامشخص ثبت شد، ابتدا گیرنده را بررسی کنید و پیامک را به‌صورت خودکار دوباره ارسال نکنید.
- هرگز نسخه پشتیبان قدیمی دیتابیس پیامک را روی صف زنده بازنویسی نکنید، زیرا خطر ارسال تکراری پیامک وجود دارد.

---

## محدودیت‌ها و نکات فنی مهم

- بیدار کردن آیفون در حالت قفل صفحه از طریق حساب رایگان لین‌فون وابسته به اینترنت و سرویس اعلان اپل است و تضمین سطح سرویس دائمی ندارد.
- پیامک‌های ارسالی و دریافتی روی پروفایل بلوتوث وابسته به پشتیبانی مدل گوشی اندرویدی و تأیید مجوز دسترسی به پیام‌ها و تاریخچه تماس روی صفحه گوشی هستند.
- نمایش وضعیت ثبت‌نام سبز یا تحویل به صف داخلی، به‌معنی اثبات کیفیت صدای دوطرفه یا تحویل نهایی پیامک توسط اپراتور نیست؛ همیشه یک تماس واقعی و یک پیامک آزمایشی را با تأیید انسانی بررسی کنید.

---

## مجوز انتشار

این پروژه تحت مجوز متن‌باز ارائه شده است؛ متن کامل آن در فایل [LICENSE](LICENSE) قرار دارد.

</div>
