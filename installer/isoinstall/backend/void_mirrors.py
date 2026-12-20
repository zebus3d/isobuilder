"""Mirrors de Void: de qué servidor baja el instalador y el sistema instalado.

La lista es la oficial de Void (/usr/share/xmirror/mirrors.lst de xmirror), solo los https.
Si el país elegido tiene uno, se usa ese; si no, el CDN global de Fastly (tier 1), que es rápido
desde cualquier sitio. En la v1 no se mide la velocidad como en Arch (mirrors.py).
"""

from __future__ import annotations

DEFAULT = "https://repo-fastly.voidlinux.org"

# (país en inglés, como lo da la ubicación del instalador; url sin la barra final)
BY_COUNTRY = [
    ('Finland', 'https://repo-fi.voidlinux.org'),   # Helsinki, Finland (tier 1)
    ('Germany', 'https://repo-de.voidlinux.org'),   # Frankfurt, Germany (tier 1)
    ('United States', 'https://mirrors.servercentral.com/voidlinux'),   # Chicago, USA (tier 1)
    ('Kazakhstan', 'https://mirror.ps.kz/voidlinux'),   # Almaty, Kazakhstan (tier 2)
    ('China', 'https://mirror.nju.edu.cn/voidlinux'),   # China (tier 2)
    ('China', 'https://mirrors.bfsu.edu.cn/voidlinux'),   # Beijing, China (tier 2)
    ('China', 'https://mirrors.cnnic.cn/voidlinux'),   # Beijing, China (tier 2)
    ('China', 'https://mirrors.tuna.tsinghua.edu.cn/voidlinux'),   # Beijing, China (tier 2)
    ('China', 'https://mirror.sjtu.edu.cn/voidlinux'),   # Shanghai, China (tier 2)
    ('Japan', 'https://repo.jing.rocks/voidlinux'),   # Tokyo, Japan (tier 2)
    ('Singapore', 'https://void.webconverger.org'),   # Singapore (tier 2)
    ('Denmark', 'https://mirrors.dotsrc.org/voidlinux'),   # Denmark (tier 2)
    ('Greece', 'https://ftp.cc.uoc.gr/mirrors/linux/voidlinux'),   # Greece (tier 2)
    ('Italy', 'https://voidlinux.mirror.garr.it'),   # Italy (tier 2)
    ('Netherlands', 'https://void.cijber.net'),   # Amsterdam, Netherlands (tier 2)
    ('Poland', 'https://void.sakamoto.pl'),   # Warsaw, Poland (tier 2)
    ('Russia', 'https://mirror.yandex.ru/mirrors/voidlinux'),   # Russia (tier 2)
    ('Sweden', 'https://ftp.lysator.liu.se/pub/voidlinux'),   # Sweden (tier 2)
    ('Sweden', 'https://mirror.accum.se/mirror/voidlinux'),   # Sweden (tier 2)
    ('Switzerland', 'https://mirror.puzzle.ch/voidlinux'),   # Bern, Switzerland (tier 2)
    ('United States', 'https://mirror.vofr.net/voidlinux'),   # Virginia, USA (tier 2)
    ('United States', 'https://mirror2.sandyriver.net/pub/voidlinux'),   # Kentucky, USA (tier 2)
    ('United States', 'https://mirror.clarkson.edu/voidlinux'),   # New York, USA (tier 2)
    ('Canada', 'https://mirror.0xem.ma/voidlinux'),   # Montreal, Canada (tier 2)
    ('Australia', 'https://mirror.aarnet.edu.au/pub/voidlinux'),   # Canberra, Australia (tier 2)
    ('Australia', 'https://ftp.swin.edu.au/voidlinux'),   # Melbourne, Australia (tier 2)
    ('Brazil', 'https://voidlinux.com.br/repo'),   # Ouro Preto, Brazil (tier 2)
]
# Repos de Void que cuelgan de cada mirror (ruta tras la url).
MAIN, NONFREE = "current", "current/nonfree"
MULTILIB, MULTILIB_NONFREE = "current/multilib", "current/multilib/nonfree"


def mirror_for(country: str) -> str:
    c = (country or "").strip().lower()
    return next((url for name, url in BY_COUNTRY if name.lower() == c), DEFAULT)


def repo_urls(mirror: str, multilib: bool) -> list[str]:
    paths = [MAIN, NONFREE] + ([MULTILIB, MULTILIB_NONFREE] if multilib else [])
    return [f"{mirror}/{p}" for p in paths]


# Void trae sus repos en /usr/share/xbps.d/*-repository-*.conf apuntando a repo-default; para
# usar otro mirror se copian a /etc/xbps.d (que tiene prioridad) cambiando la url, como dice
# el manual de Void («Changing mirrors»).
OFFICIAL = "https://repo-default.voidlinux.org"


def set_mirror_script(mirror: str) -> str:
    return ("mkdir -p /etc/xbps.d && for f in /usr/share/xbps.d/*-repository-*.conf; do "
            f"sed 's|{OFFICIAL}|{mirror}|g' \"$f\" > /etc/xbps.d/\"$(basename \"$f\")\"; done")
