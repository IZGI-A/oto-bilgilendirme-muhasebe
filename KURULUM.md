# Tahakkuk Mail – Kurulum ve Kullanım

## 1. Programı açma

1. Son sürümü indirin: https://github.com/IZGI-A/oto-bilgilendirme-muhasebe/releases/latest/download/TahakkukMail.exe
   ve bilgisayarda kalıcı bir yere kopyalayın (ör. `C:\TahakkukMail\`).
2. Çift tıklayın. Tarayıcıda program sayfası açılır: **http://tahakkukmail.localhost**
   Bu adres sadece bu bilgisayarda çalışır, internete açık değildir. Tarayıcıda yer imlerine ekleyebilirsiniz.
   Bilgisayarda 80 portunu kullanan başka bir program varsa adres `http://tahakkukmail.localhost:8765` olur.
3. Tarayıcı sekmesini kapatsanız bile program arka planda çalışmaya devam eder. Sayfayı tekrar açmak için `.exe`'ye yeniden çift tıklamanız yeterli.
4. Masaüstüne kısayol: `.exe`'ye sağ tıklayın → *Gönder* → *Masaüstü (kısayol oluştur)*.

Program sadece bu bilgisayardan açılabilir, ağdaki diğer bilgisayarlar erişemez.
Veriler (mükellef listesi, gönderim geçmişi, ayarlar) `%APPDATA%\TahakkukMail` klasöründe tutulur.

### Windows Defender uyarısı verirse
Bu tür paketlenmiş programlar bazen yanlışlıkla şüpheli olarak işaretlenir.
- "Windows bilgisayarınızı korudu" ekranında: **Ek bilgi** → **Yine de çalıştır**.
- Dosya karantinaya alındıysa: *Windows Güvenliği* → *Virüs ve tehdit koruması* → *Koruma geçmişi* → ilgili kayıt → **Cihazda izin ver**.

## 2. Mail hesabının bağlanması (tek seferlik)

Varsayılan ve önerilen yöntem **Gmail**dir; Azure kaydı gerekmez.

### Gmail
Gmail dış programların normal şifreyle girmesine izin vermez; sadece bu program için bir **uygulama şifresi** oluşturulur.

1. Gmail hesabıyla https://myaccount.google.com/security adresine girin, **2 Adımlı Doğrulama** kapalıysa açın.
2. https://myaccount.google.com/apppasswords adresinde ad olarak `Tahakkuk Mail` yazıp **Oluştur**'a tıklayın.
3. Gösterilen 16 harfli şifreyi kopyalayın (pencere kapanınca tekrar gösterilmez).
4. Programda **Ayarlar** → **Mail hesabı**:
   - **Gönderen mail adresi:** `sirket@gmail.com`
   - **Gönderen adı:** alıcının göreceği ad
   - **Gönderim yöntemi:** *Gmail*
   - **Gmail uygulama şifresi:** kopyaladığınız 16 harfli şifre (boşluklar önemli değil)
5. **Ayarları kaydet**. Şifre alanının yanında yeşil **kayıtlı** işareti görünür.
6. Sayfanın altındaki **Test maili gönder** ile deneyin.

Şifre ayar dosyasına yazılmaz; bilgisayarın şifreli kasasında (Windows Kimlik Bilgisi Yöneticisi) saklanır. Google hesabının ana şifresi değişirse uygulama şifresi iptal olur; yenisini oluşturup aynı alana girin.

### Alternatif: Hotmail / Outlook.com

Microsoft, Hotmail hesaplarına dışarıdaki programların yalnızca şifreyle girmesine izin vermiyor. Programın Microsoft girişiyle mail gönderebilmesi için Microsoft'tan bir **uygulama kimliği (Client ID)** almak gerekiyor. Bu işlem ücretsiz ve yaklaşık 10–15 dakika sürer.

#### Azure uygulama kaydı
1. https://portal.azure.com adresine `sirketadi@hotmail.com` hesabıyla giriş yapın.
   "Kiracıya dış kullanıcı olarak eklenmesi gerekiyor" hatası çıkarsa hesabın henüz Azure dizini yoktur: önce https://azure.microsoft.com/free ile ücretsiz Azure hesabı açın (kart sadece doğrulama için istenir), sonra portala tekrar girin.
2. Üstteki arama kutusuna **App registrations** (Uygulama kayıtları) yazın ve açın.
3. **New registration** (Yeni kayıt):
   - **Name:** `Tahakkuk Mail`
   - **Supported account types:** *Personal Microsoft accounts only* (Yalnızca kişisel Microsoft hesapları)
   - **Redirect URI:** boş bırakın
   - **Register**'a tıklayın.
4. Açılan sayfadaki **Application (client) ID** değerini kopyalayın. Bu sizin Client ID'niz.
5. Sol menüden **Authentication** → en alttaki **Allow public client flows** seçeneğini **Yes** yapın → **Save**.
6. Sol menüden **API permissions** → **Add a permission** → **Microsoft Graph** → **Delegated permissions** → `SMTP.Send` ve `offline_access` işaretleyin → **Add permissions**.

#### Programda bağlama
1. Programda **Ayarlar** sayfasını açın.
2. **Gönderen mail adresi:** `sirketadi@hotmail.com`
3. **Gönderim yöntemi:** *Hotmail / Outlook.com*
4. **Azure uygulama kimliği:** kopyaladığınız Client ID.
5. **Ayarları kaydet** → aşağıda **Hesabı bağla**.
6. Gösterilen adresi açın, ekrandaki kodu girin, Hotmail hesabıyla giriş yapıp izin verin.
7. "Hesap bağlandı" yazısını görünce **Test maili gönder** ile deneyin.

Giriş bilgisi Windows'un şifreli deposunda saklanır ve otomatik yenilenir. Hotmail şifresi değişirse veya uzun süre kullanılmazsa tekrar **Hesabı bağla** demeniz gerekebilir.

### Alternatif: diğer SMTP sunucusu
Şirket / hosting maili için **Diğer SMTP sunucusu** seçilir; hosting firmasının verdiği sunucu, port ve şifre girilir.

## 3. İlk ayarlar

1. **Ayarlar → Zirvedata klasörü:** **Gözat…** ile `zirvenet\zirvedata` klasörünü seçin (ör. `Z:\zirvenet\zirvedata`). Kaydedince klasör kontrol edilir ve kaç kişi klasörü bulunduğu gösterilir.
   **Tahakkuk klasörleri:** her kişi klasöründe taranacak yollar. Varsayılan olarak iki yol gelir: `DOKÜMANLAR/TAHAKKUK` ve `DOKÜMANLAR/E_BİLDİRGE/TAHAKKUK`. Her satıra bir yol yazılır; eklenen her yol taranır.
2. **Mail şablonu:** konu ve içerik metnini düzenleyin. `{firma}`, `{baslangic}`, `{bitis}`, `{dosya_listesi}` alanları otomatik doldurulur.
3. **Mükellefler → Excel'den içe aktar:** mükellef listesini yükleyin. Excel'in ilk satırında şu sütunlar olmalı:

   | Firma Ünvanı | Vergi No | TC Kimlik No | SGK Sicil No | Mail Adresi |
   |---|---|---|---|---|

   - Birden fazla mail adresi `;` ile ayrılır.
   - Firma ünvanı, Zirvedata'daki kişi klasörünün adıyla eşleştirilir. Büyük/küçük harf, Türkçe karakter ve "LTD. ŞTİ." / "Limited Şirketi" gibi yazım farkları önemsenmez.
   - Önizlemede yeni, güncellenecek ve hatalı satırlar gösterilir. **Onayla ve kaydet** demeden hiçbir şey değişmez.

## 4. Günlük kullanım

1. **Gönderim** sayfasında tarih aralığını seçip **Tara**'ya tıklayın.
2. Önizleme tablosunu kontrol edin:
   - ✅ **Hazır:** gönderilecek
   - ⚠️ **Mail adresi yok:** mükellef kaydına mail ekleyin
   - ❌ **Eşleşmedi:** klasör hiçbir mükellefle eşleşmedi. **Eşleşmeyen Klasörler** sayfasından bağlayın.
   - ↺ **Daha önce gönderildi:** bu dosyalar önceden gönderilmiş. Varsayılan olarak seçili gelmez, isterseniz işaretleyip tekrar gönderebilirsiniz.
3. Gönderilecek dosyaları işaretleyip **Seçilenleri gönder**. Her mükellefe tüm dosyaları tek mailde gider. Ekler 20 MB'ı aşarsa otomatik olarak birden fazla maile bölünür.
4. Gönderim arka planda yürür, ilerleme ekranda görünür. **Durdur** ile durdurulabilir.
5. Program kapanır veya elektrik giderse, tekrar açıldığında "yarım kalan gönderim" uyarısı çıkar. **Devam et** ile kalan yerden sürer.
6. **Geçmiş** sayfasında kime ne gönderildiği, hatalar ve tekrar deneme seçeneği bulunur. Liste Excel'e aktarılabilir.

### Günlük gönderim limiti
Kişisel hesaplarda günlük gönderim limiti vardır (Gmail yaklaşık 500, Hotmail yaklaşık 300 alıcı) ve çok hızlı toplu gönderim hesabın geçici olarak kısıtlanmasına yol açabilir. Limit aşılırsa gönderim kendiliğinden durur, kalanlar "bekliyor" olarak kalır. Ertesi gün **Devam et** ile tamamlanabilir.

## 5. Sorun giderme

| Sorun | Çözüm |
|---|---|
| "Zirvedata klasörüne erişilemiyor" | Ağ diski (ör. `Z:`) bağlı mı kontrol edin, Dosya Gezgini'nde klasörü bir kez açın. |
| "Gmail uygulama şifresi kayıtlı değil" | Ayarlar → Gmail uygulama şifresi alanını doldurup kaydedin. |
| Gmail: "Mail sunucusu girişi reddetti" (535) | Uygulama şifresi yanlış veya iptal olmuş; yeni uygulama şifresi oluşturup girin. Normal Gmail şifresi çalışmaz. |
| "Hotmail hesabı bağlı değil veya oturum süresi doldu" | Ayarlar → **Hesabı bağla**. |
| Hotmail: "Mail sunucusu girişi reddetti" | Outlook.com'da *Ayarlar → Posta → Eşitle (POP ve IMAP)* bölümünde cihaz/uygulama erişimine izin verildiğini kontrol edin. Ardından hesabı tekrar bağlayın. |
| Bir mükellefin klasörü sürekli "Eşleşmedi" | Eşleşmeyen Klasörler sayfasından elle bağlayın. Bağlantı kalıcıdır. |
| Hata ayrıntısı gerekiyor | Kayıt dosyası: `%APPDATA%\TahakkukMail\logs\app.log` |

---

## Geliştirici notları

```bat
python -m venv .venv
.venv\Scripts\pip install -r requirements.txt
.venv\Scripts\python -m pytest
.venv\Scripts\python -m app.main          :: geliştirme modunda çalıştırma
.venv\Scripts\python -m scripts.perf      :: performans ölçümü
.venv\Scripts\pyinstaller build.spec      :: dist\TahakkukMail.exe üretir
```

`.exe` Windows üzerinde derlenmelidir. PyInstaller başka bir işletim sisteminden Windows için çıktı üretemez.
GitHub'da her `main` gönderiminde Actions bir artifact üretir; GitHub'da **Release yayınlandığında** exe o sürüme eklenir ve yukarıdaki kalıcı bağlantıdan indirilebilir.
