# ADR 0015: Ömür boyu hafıza (40 yıl)

Tarih: 2026-11-25 · Durum: kabul edildi, adım 1 yapıldı (sahip: "40 sene sonra bu adamı
hatırlayacak mı? Testler yaz, 40 yıl üstünden geçsin")

## Bağlam

EVA bir insanı yıllarca tanıyacak; Miras (§8) da kişinin onlarca yıllık öz-modelinden kurulur.
Hafıza sistemi (§6) ilk gün için yazılmıştı. 40 yıllık bir kullanıcıyı simüle eden test
(`backend/tests/test_memory_40_years.py`: 2026-2065, günde 3 anı, ~44 bin anı, farklı yıllara
gömülü 8 "iğne" anı) mevcut sistemde şunları gösterdi:

| Sorun | Sonuç |
|---|---|
| Arama, eşleşen anıların yalnızca **en yeni 2000**'ini aday alıyordu | 2026-2028 anılarının hepsi kayıp (8 iğnenin 4'ü bulunamadı) |
| Persona başına **5000 anı** sınırı | 4-5 yılda doluyor, sonra yeni anı kaydedilmiyor (409) |
| Anı çıkarmada modele yalnızca en önemli 50 anı gösteriliyordu | eski anılar görünmüyor, aynı şey tekrar tekrar ekleniyor |
| Büyük resim yok | EVA "bu insanın hayatı nasıl geçti"yi bilmiyor; yalnızca mesajla ilgili parçaları görüyor |
| SQLite'ta arama p50 79 ms | hedef 20 ms (§4.4); `LIKE '%kök%'` tabloyu baştan sona tarıyor |

## Karar

**İlke 1: Asıl kaynak ham veridir.** Anılar ve konuşma metinleri asıl kaynaktır. Vektörler
(embedding) ve özetler türetilmiş veridir: model değişince ham veriden yeniden üretilir.
40 yılda modeller defalarca değişecek; bugün saklamadığımız bir şeyi hiçbir model geri getiremez.

**İlke 2: İki katmanlı hatırlama.**
- *Büyük resim:* hayatın her yılı için 2-3 cümlelik özet (`memory_summaries`). Hepsi her
  mesajda prompt'a girer (40 yıl x en fazla 400 karakter, ~4-5 bin token).
- *Ayrıntı:* mesajla ilgili anılar aramayla gelir (en fazla 6 + en önemli 3 kalıcı bilgi).

**İlke 3: Unutmak her katmanda unutmaktır (§6.4).** Bir anı silinince o yılın özeti aynı
işlemde silinir, sonra kalan anılardan yeniden üretilir. Vektör zaten anıyla silinir.

### Adım 1 (bu ADR ile yapıldı)

1. **Nadir kelime ağırlığı (IDF):** veritabanı her kökün kaç anıda geçtiğini aynı sorguda
   sayar (pencere fonksiyonu `SUM() OVER ()`) ve adayları buna göre sıralar. "Karabaş" bir anıda,
   "adı" binlercesinde geçer; ilki çok daha değerlidir. Bellekteki puanlama da aynı ağırlığı
   kullanır. Tek sorgu kuralı (§4.3) korunur.
2. **Kapasite:** persona başına sınır 200.000 (40 yıl x günde ~13 anı).
3. **Anı çıkarmada ilgili eski anılar:** modele en önemli 30 anı + sohbetle ilgili 30 anı
   (aynı arama fonksiyonuyla) gösterilir; tekrar eklemek yerine günceller.
4. **Yıl özetleri:** `memory_summaries` tablosu (kullanıcı + persona + yıl, tekil), `summarize_year`
   arka plan işi (`llm.background`), `services/memory_summary.py`. Anı ekleme, düzenleme, silme ve
   otomatik çıkarma ilgili yılın işini sıraya koyar (yıl başına tek bekleyen iş). Yıl: olay tarihi
   biliniyorsa o, yoksa anlatıldığı yıl. Dışa aktarmada (`life_summaries`) yer alır.
5. **Postgres trigram indeksi** (`pg_trgm`, `ix_memories_search_trgm`): `LIKE '%kök%'` aramasını
   indeksten yapar. SQLite'ta düz indeks (yalnızca şema eşitliği için).

Sonuç (SQLite, 43.808 anı): 8 iğnenin 8'i bulunuyor, 40. yılda yeni anı kabul ediliyor, 40 yıl
özeti sırayla prompt'a giriyor, unutulan anı özetten de çıkıyor. Arama p50 ~105 ms (SQLite tam
tarama); Postgres + trigram ölçümü Docker kurulunca yapılacak, hedef p50 < 20 ms.

### Adım 2: anlam araması (embedding)

Kelimeyle bulunamayan sorular için: "Küçükken evcil hayvanın var mıydı?" sorusu "köpeğimin adı
Karabaş'tı" anısını bulamaz (testte `xfail` olarak duruyor; embedding bağlanınca geçmeli).

- **Sağlayıcı önerisi:** açık ağırlıklı, kendimiz çalıştırabileceğimiz bir model. 40 yıllık bir
  üründe vektörleri üreten modelin bize ait olması bağımsızlık demek (§1). Aday: **Qwen3-Embedding**
  (Apache-2.0, çok dilli; 0.6B sürümü CPU'da bile çalışır). Karşılaştırma: BGE-M3 (MIT),
  Türkçeye özel modeller (TR-MTEB), kapalı API'ler (OpenAI, Gemini). **Karar Türkçe testiyle
  verilir** (STT gibi): 40 yıl testine anlamla sorulan iğneler eklenir, adaylar aynı veride yarışır.
- `memory_embeddings`'e model adı da yazılır; model değişince eski vektörler yeniden üretilir
  (yeniden-embedding işi). Ham metin saklandığı için bu yalnızca maliyet, veri kaybı değil.
- Sıcak yolda sorgunun vektörü süre sınırlı alınır (kriz bekçisi gibi, ~150 ms); yetişmezse
  yalnızca kelime araması kullanılır. Postgres'te `pgvector` HNSW indeksi.

### Adım 3: daha uzun ufuk

- Yıllar çoğalınca dönem özetleri (on yıllar / "hayat dönemleri": okul, ilk iş, evlilik...).
- Kişi grafiği (kim kimdir, ilişki ne zaman değişti) ve değişen bilgilerin geçmişi: "Ankara'da
  yaşıyor" -> "2040'ta İzmir'e taşındı" bilgisi üzerine yazılmaz, tarihçeyle tutulur. Şu an
  otomatik güncelleme eski metnin üzerine yazıyor; Miras için tarihçe değerli.
- Önem puanının zamanla yeniden değerlendirilmesi.

## Sonuçlar

- (+) Eski anılar kaybolmuyor; ölçülebilir hatırlama testi var (her değişiklikte koşar).
- (+) Büyük resim her mesajda hazır; özetler ve vektörler ham veriden yeniden üretilebilir.
- (−) Prompt her mesajda 4-5 bin token büyüyebilir (40 yıllık kullanıcıda); önbellek ve
  dönem özetleriyle azaltılacak.
- (−) Her anı değişikliği o yılın özetini yeniden ürettirir (`llm.background` maliyeti); yıl
  başına tek bekleyen işle sınırlı.
