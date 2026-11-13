"""Daftar kecil suffix publik dan domain hosting bersama (review R2 M3), tanpa dependensi.

Wildcard `*.<base>` di allowlist browser berarti "semua subdomain milik satu pemilik". Bila
`<base>` adalah suffix publik (`co.id`, `co.uk`) atau platform tempat siapa pun bisa membuat
subdomain (`github.io`, `vercel.app`), wildcard itu membuka situs milik siapa saja. Host persis
di domain tersebut (`binance.github.io`) dan wildcard yang lebih dalam (`*.binance.github.io`)
tetap boleh. Satu label (`*.com`) sudah ditolak oleh pola domain.

Daftar sengaja kecil dan dikurasi, bukan Public Suffix List lengkap: cukup untuk kesalahan
konfigurasi yang realistis di TAOS (sumber riset crypto, situs Indonesia).
"""

MULTI_LABEL_SUFFIXES = frozenset(
    {
        # Indonesia
        "co.id", "or.id", "ac.id", "go.id", "web.id", "my.id", "sch.id", "net.id", "biz.id",
        "mil.id", "ponpes.id", "desa.id",
        # lainnya yang umum
        "co.uk", "org.uk", "ac.uk", "gov.uk", "me.uk", "ltd.uk", "plc.uk", "net.uk",
        "com.au", "net.au", "org.au", "edu.au", "gov.au",
        "co.jp", "ne.jp", "or.jp", "ac.jp", "go.jp",
        "com.br", "net.br", "org.br", "com.sg", "edu.sg", "gov.sg", "com.my", "org.my",
        "com.cn", "net.cn", "org.cn", "com.hk", "org.hk", "com.tw", "org.tw", "co.kr", "or.kr",
        "co.in", "net.in", "org.in", "co.nz", "org.nz", "co.za", "org.za", "com.mx", "com.ar",
        "com.tr", "com.ph", "com.vn", "co.th", "in.th", "com.pk", "com.ng", "com.eg", "co.il",
        "com.ua", "com.pl", "co.ke",
    }
)  # fmt: skip

SHARED_HOSTING = frozenset(
    {
        "github.io", "githubusercontent.com", "gitlab.io", "pages.dev", "workers.dev", "r2.dev",
        "trycloudflare.com", "vercel.app", "netlify.app", "herokuapp.com", "web.app",
        "firebaseapp.com", "appspot.com", "googleusercontent.com", "blogspot.com",
        "cloudfront.net", "amazonaws.com", "s3.amazonaws.com", "azurewebsites.net",
        "blob.core.windows.net", "glitch.me", "repl.co", "replit.app", "onrender.com",
        "fly.dev", "deno.dev", "surge.sh", "ngrok.io", "ngrok-free.app", "ngrok.app",
        "readthedocs.io",
    }
)  # fmt: skip


def shared_base_reason(domain: str) -> str | None:
    """Alasan menolak `*.<domain>`, atau None bila domain itu milik satu pemilik."""
    if domain in MULTI_LABEL_SUFFIXES:
        return "is a public suffix"
    if domain in SHARED_HOSTING:
        return "is shared user-content hosting"
    return None
