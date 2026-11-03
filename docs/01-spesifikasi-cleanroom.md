# Spesifikasi Clean-Room: Pola Arsitektur Agent

Dokumen ini adalah **Fase A clean-room**. Isinya pola arsitektur dan perilaku yang dipelajari dari
Hermes Agent (Nous Research, MIT), ditulis ulang dengan bahasa sendiri pada level ide, kontrak, dan
invariant. Dokumen ini **tidak memuat kode, nama file, signature, atau struktur internal Hermes**.

Aturan Fase B (implementasi TAOS):
- Implementasi ditulis hanya dari dokumen ini dan `02-rancangan-taos.md`.
- Jangan membuka, menyalin, atau mem-parafrase baris kode dari `upstream/`.
- Nama kelas, modul, dan skema TAOS dipilih sendiri sesuai domain trading.
- Catatan asal-usul ada di `03-catatan-provenance.md`.

---

## P1. Inti agent sebagai "pinggang sempit"

Inti agent sengaja dibuat kecil: loop percakapan, eksekusi tool, dan persistensi. Kemampuan
ditambahkan di pinggir lewat tool, skill (playbook teks), plugin, dan server MCP. Tool inti harus
langka karena semua skema tool dikirim ke model di setiap panggilan, jadi tiap tool menambah biaya
dan kebingungan.

## P2. Loop giliran (turn) berbasis fase

Satu giliran adalah loop: bangun konteks → panggil model → jika ada tool call, jalankan lalu ulangi
→ jika teks final, lewati gerbang berhenti → finalisasi.

- Tiap fase adalah fungsi kecil terpisah yang menerima state loop dan mengembalikan **verdict**
  bertipe: `lanjut`, `keluar-loop`, atau `kembalikan-hasil`, plus field state yang berubah.
- **Persist sebelum eksekusi**: niat tool call dari model disimpan ke DB *sebelum* tool dijalankan,
  sehingga crash di tengah tidak menghilangkan jejak tindakan.
- **Anggaran iterasi**: penghitung thread-safe yang dibagi dengan sub-agent, dengan satu panggilan
  "grace" untuk merangkum saat anggaran habis.
- **Interrupt**: flag yang bisa diset dari thread lain, dicek di awal tiap iterasi dan saat menunggu
  model; ada juga pesan "steer" yang disisipkan setelah hasil tool terbaru.
- **Gerbang berhenti**: sebelum jawaban final diterima, serangkaian pemeriksa bisa menyuntikkan
  pesan "dorongan" dan memaksa loop lanjut (mis. "verifikasi dulu").
- Tool call yang namanya tidak dikenal menghasilkan hasil-error, bukan crash. Call duplikat dibuang.

## P3. Abstraksi model dua lapis

- **Profil provider**: data deklaratif (nama, base URL, env var kunci, model aux default) plus hook
  opsional (daftar model, panjang konteks, biaya, header).
- **Transport**: per format wire (chat-completions, messages-API, dsb.) mengonversi pesan/tool ke
  format provider dan menormalkan respons ke satu bentuk: `konten, daftar tool call, alasan selesai,
  reasoning, usage`.
- **Model aux murah** dipanggil lewat satu fungsi `panggil_llm(tugas=...)`; tiap tugas (ringkasan,
  kompresi, klasifikasi) bisa diarahkan ke model berbeda via konfigurasi.

## P4. Prompt sistem beku per sesi

Prompt sistem dirakit sekali di awal sesi dari tiga tingkat: stabil (identitas, panduan tool),
konteks (instruksi proyek/platform), volatil (indeks skill, snapshot memori, waktu). Setelah itu
**byte-identik sampai sesi berakhir** demi prompt caching. Informasi baru selama sesi masuk lewat
pesan user atau hasil tool, bukan dengan membangun ulang prompt. Toolset juga beku per sesi.
Satu-satunya pengecualian adalah kompresi konteks.

## P5. Kompresi konteks

Mesin kompresi yang bisa diganti, dengan kontrak: `perlu_kompres(token)`, `kompres(pesan) -> pesan`.
Algoritma default:
1. Pangkas body hasil tool lama (tanpa LLM).
2. Lindungi bagian kepala dan ekor (berdasarkan anggaran token).
3. Ringkas bagian tengah dengan model aux.
4. Bersihkan pasangan tool-call/hasil yang yatim.

Dipicu di sekitar 50% jendela konteks.

## P6. Memori dua lapis

- **Built-in**: dua file catatan kecil berbatas karakter (catatan agent dan profil user), dimuat
  sebagai snapshot beku ke prompt. Penulisan selama sesi hanya ke disk.
- **Provider memori** (ABC): `inisialisasi`, `blok_prompt`, `prefetch(query)`,
  `sinkron_giliran(user, asisten)`, `saat_akhir_sesi`, `saat_sebelum_kompresi`, `saat_delegasi`.
  Hasil prefetch disuntikkan sebagai blok berpagar di pesan user tiap giliran.
- **Review latar belakang**: tiap N giliran, sebuah fork agent meninjau percakapan lalu menulis
  memori dan/atau skill.

## P7. Skill dan kurator

- Skill adalah folder berisi `SKILL.md` dengan frontmatter (nama, deskripsi singkat, versi, tag,
  kategori), plus folder opsional `scripts/`, `references/`, `templates/`.
- Hanya **indeks ringkas** skill yang masuk prompt. Model memuat isi penuh sesuai kebutuhan lewat
  tool "lihat skill".
- Agent bisa membuat atau menambal skill sendiri.
- **Kurator** berjalan berkala: skill buatan agent bergeser `aktif → basi → arsip` berdasarkan
  waktu tak terpakai. Kurator tidak pernah menghapus, skill yang di-pin dikecualikan, dan ada backup
  sebelum kurator berjalan.

## P8. Delegasi sub-agent

Parent memanggil tool delegasi dengan tujuan dan konteks. Child adalah agent baru dengan prompt
sendiri, tanpa memori dan tanpa file konteks, dengan toolset terbatas dan skema output opsional.

- Tool tertentu diblokir untuk child: delegasi lagi, memori, kirim pesan, dan penjadwalan.
- Kedalaman delegasi dan jumlah child bersamaan dibatasi.
- Hanya ringkasan yang kembali ke parent, dipangkas sesuai anggaran prompt parent.

## P9. Registry tool dan pipeline dispatch

- Entri tool berisi: nama, toolset, skema JSON, handler, `cek_ketersediaan` (apakah layanan
  terjangkau/diaktifkan; hasilnya di-cache singkat), env yang dibutuhkan, timeout, dan batas ukuran
  hasil.
- Skema divalidasi saat registrasi. Nama yang bentrok ditolak kecuali override eksplisit.
- Tool hanya terlihat oleh model jika ada toolset aktif yang mencantumkannya.
- Pipeline dispatch:
  1. Normalisasi argumen.
  2. Middleware request.
  3. **Hook pra-panggilan** yang bisa mengembalikan `blok` atau `minta-persetujuan`; gagal berarti
     tertutup.
  4. Eksekusi.
  5. Hook pasca-panggilan dan transformasi hasil.
- Semua exception menjadi hasil-error JSON yang disanitasi dan dibatasi panjangnya.
- Handler hanya menerima argumen yang dideklarasikan di signature-nya.

## P10. Gerbang persetujuan

- Lantai mutlak: pola terlarang dan daftar tolak dari user selalu menang, bahkan dalam mode bypass.
- Mode: manual, smart (LLM penjaga), atau off.
- Keputusan: sekali, sesi, selalu, atau tolak. **Timeout berarti tolak.** Diam bukan persetujuan.
- Pemutus sirkuit: setelah N penolakan beruntun, keputusan dieskalasi.
- Mode tanpa pengawasan (cron) default tolak.

## P11. Plugin

Manifest YAML (nama, versi, jenis, env yang dibutuhkan, tool yang disediakan, hook, skema config).
Fungsi `register(ctx)` menerima konteks yang bisa mendaftarkan tool, hook, middleware, perintah,
bagian prompt, dan provider. Plugin tidak boleh menyentuh file inti. Penemuan plugin dilakukan dari
folder bawaan, folder user, dan entry point paket.

## P12. Integrasi MCP

Server MCP eksternal (stdio/HTTP) dikonfigurasi di config. Tool-nya didaftarkan sebagai toolset
`mcp-<server>` dengan filter include/exclude. Server berstatus "untrusted" memerlukan persetujuan
untuk tool yang bisa menulis. Ada batas belanja per tool per percakapan.

## P13. Konfigurasi, rahasia, profil

- Config YAML bertingkat: default → file profil → overlay terkelola.
- File `.env` **hanya untuk rahasia**. Rahasia dibaca lewat fungsi scope yang gagal tertutup.
- **Profil** adalah home terisolasi: config, rahasia, DB, jadwal, dan log masing-masing terpisah.
  Satu proses bisa melayani banyak profil, dan kode di luar giliran wajib mengikat scope profil
  secara eksplisit.

## P14. Penjadwal

- Job disimpan di file JSON berkunci. Jadwal bisa berupa durasi, cron 5-field, atau satu kali (ISO).
- Tick mengambil lock, mencari job jatuh tempo, lalu **memajukan `next_run` sebelum dispatch**
  sehingga job dijalankan paling banyak sekali.
- **Ledger eksekusi** (SQLite) menolak eksekusi ganda untuk slot yang sama. Status terminal tidak
  bisa diubah.
- Varian job:
  - skrip-pra (stdout disuntikkan ke prompt);
  - skrip-saja (tanpa LLM);
  - **mode monitor**: output sumber di-hash, dan agent hanya dibangunkan saat ada perubahan, dengan
    diff disuntikkan ke prompt;
  - rantai output antar job.
- Hasil dikirim ke target (chat asal, channel, atau semua). Antrian pengiriman memastikan tiap pesan
  diklaim paling banyak sekali, dan hasil yang tidak diketahui tidak diulang.

## P15. Papan tugas multi-agent

- Tabel tugas berisi: status (triage → todo → ready → running → blocked/review → done), penerima
  (profil), prioritas, kunci idempotensi, lease klaim dengan kedaluwarsa, heartbeat, dan batas
  runtime.
- DAG dependensi antar tugas, plus riwayat tiap percobaan.
- Dispatcher per tick:
  1. Reklaim worker mati.
  2. Promosikan tugas yang siap.
  3. Klaim secara atomik.
  4. Spawn worker.
- Pemutus sirkuit memblokir tugas setelah N kegagalan beruntun. Worker hanya berinteraksi dengan
  papan lewat tool (selesai, blokir, komentar, buat, heartbeat, minta review).

## P16. Gateway pesan

- ABC adapter platform: `sambung`, `putus`, `kirim(chat, konten) -> HasilKirim`, `edit_pesan`,
  `kirim_permintaan_persetujuan`, dan `set_penangan_pesan`.
- Pesan masuk menjadi event dengan sumber (platform, chat, user). Kunci sesi dibentuk dari
  platform:chat:thread:user.
- Jika sesi sibuk, pesan baru diantrikan. Perintah persetujuan selalu memotong antrian.
- Streaming dilakukan dengan mengedit satu pesan secara progresif.

## P17. State dan observabilitas

- SQLite mode WAL dengan banyak pembaca dan satu penulis. Tabel utamanya: sesi (model, token,
  biaya), pesan (role, konten, tool call), dan usage per model per tugas.
- Indeks FTS5 lewat trigger, untuk pencarian riwayat.
- Logging berotasi lewat satu antrian async. Ada **formatter yang meredaksi rahasia**, log dipisah
  per profil, dan tiap record diberi tag ID sesi.

## P18. Model proses

- Satu daemon pemilik per deployment memegang DB writer, penjadwal, dispatcher, dan adapter.
- CLI, TUI, dan web adalah klien RPC tipis. Menutup klien tidak menghentikan daemon.
- Permintaan server→klien (persetujuan, klarifikasi) memblokir thread agent sampai dijawab.
