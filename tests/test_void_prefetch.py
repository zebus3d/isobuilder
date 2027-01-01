from pathlib import Path

from isoinstall.backend import void_prefetch as vp

TX = """xbps-triggers-0.131_1 install x86_64 https://repo-fastly.voidlinux.org/current 34936 10856
isoinstall-0.1.0_1 install noarch /opt/x/repo 100 50
fonts-1_1 install noarch https://repo-fastly.voidlinux.org/current 10 4
base-system-0.114_2 install x86_64 https://repo-fastly.voidlinux.org/current 848
old-1_1 remove x86_64 https://repo-fastly.voidlinux.org/current 10 4
"""


def test_parse_solo_lo_de_internet():
    items = vp.parse_transaction(TX)
    assert [i.filename for i in items] == ["xbps-triggers-0.131_1.x86_64.xbps", "fonts-1_1.noarch.xbps",
                                           "base-system-0.114_2.x86_64.xbps"]
    assert items[2].size == 848                 # metapaquete: sin la columna del tamaño instalado
    assert items[0].size == 10856


def test_curl_config_paquete_y_firma(tmp_path):
    items = vp.parse_transaction(TX)[:1]
    cfg = vp.curl_config(items, tmp_path)
    assert 'url = "https://repo-fastly.voidlinux.org/current/xbps-triggers-0.131_1.x86_64.xbps"' in cfg
    assert ".xbps.sig2\"" in cfg and cfg.count("output = ") == 2


def test_keep_good_descarta_incompletos(tmp_path: Path):
    tmp, cache = tmp_path / "tmp", tmp_path / "cache"
    tmp.mkdir(), cache.mkdir()
    good, short, nosig = vp.parse_transaction(TX)[1], vp.Item("a-1_1", "x86_64", "https://x", 10), \
        vp.Item("b-1_1", "x86_64", "https://x", 3)
    (tmp / good.filename).write_bytes(b"1234"); (tmp / (good.filename + ".sig2")).write_bytes(b"s")
    (tmp / short.filename).write_bytes(b"12"); (tmp / (short.filename + ".sig2")).write_bytes(b"s")
    (tmp / nosig.filename).write_bytes(b"123")
    assert vp.keep_good([good, short, nosig], tmp, cache) == 1
    assert sorted(p.name for p in cache.iterdir()) == [good.filename, good.filename + ".sig2"]
    assert vp.missing([good, short], cache) == [short]


def test_on_mirror_cambia_solo_el_servidor():
    assert vp.on_mirror("https://repo-fastly.voidlinux.org/current/nonfree", "https://m/void") == \
        "https://m/void/current/nonfree"
    assert vp.on_mirror("/opt/x/repo", "https://m") == "/opt/x/repo"


def test_xbps_usa_el_bundle_de_ca_del_sistema(monkeypatch, tmp_path):
    bundle = tmp_path / "ca-certificates.crt"
    bundle.write_text("x")
    monkeypatch.setattr(vp, "CA_BUNDLES", (str(tmp_path / "no-existe"), str(bundle)))
    env = vp.xbps_env({"XBPS_ARCH": "x86_64"})
    assert env["SSL_CA_CERT_FILE"] == str(bundle)
    assert vp.xbps_env({"XBPS_ARCH": "x86_64", "SSL_CA_CERT_FILE": "/otro"})["SSL_CA_CERT_FILE"] == "/otro"


def test_curl_config_reparte_y_grandes_primero(tmp_path):
    items = [vp.Item("a-1_1", "x86_64", "https://f/current", 10),
             vp.Item("b-1_1", "x86_64", "https://f/current", 999)]
    cfg = vp.curl_config(items, tmp_path, ["https://uno", "https://dos"])
    urls = [ln for ln in cfg.splitlines() if ln.startswith("url")]
    assert urls[0] == 'url = "https://uno/current/b-1_1.x86_64.xbps"'
    assert urls[2] == 'url = "https://dos/current/a-1_1.x86_64.xbps"'


def test_medir_ordena_descarta_y_hace_rampa(monkeypatch):
    from isoinstall.backend import void_mirrors as vm
    speeds = {"https://repo-fastly.voidlinux.org": 3e6, "https://repo-de.voidlinux.org": 2e6,
              "https://repo-fi.voidlinux.org": 0.5e6}            # servercentral: no responde
    ramp = {4: 8e6, 8: 12e6, 16: 12.5e6}                        # a 16 ya no sube un 15 %
    st = vm.measure("Paraguay", ramp=lambda pool, n: ramp[n], measure_one=speeds.get)
    assert st["mirrors"] == ["https://repo-fastly.voidlinux.org", "https://repo-de.voidlinux.org"]
    assert st["workers"] == 8 and st["measured"]
    st = vm.measure("", ramp=lambda pool, n: None, measure_one=speeds.get)   # 429 en la rampa
    assert st["workers"] == 8                                   # Fastly (CDN): 8 como mínimo
    st = vm.measure("", ramp=lambda pool, n: None,
                    measure_one={"https://repo-de.voidlinux.org": 2e6}.get)
    assert st["workers"] == 4
    st = vm.measure("", ramp=lambda pool, n: None, measure_one=lambda m: None)
    assert st["mirrors"] == [vm.DEFAULT] and not st["measured"]


def test_confs_de_repos():
    from isoinstall.backend import void_mirrors as vm
    c = vm.repo_confs("https://m", multilib=True)
    assert c["10-repository-nonfree.conf"].endswith("repository=https://m/current/nonfree\n")
    assert len(c) == 4 and len(vm.repo_confs("https://m", multilib=False)) == 2
    assert "https://repo-de.voidlinux.org" == vm.candidates("Germany")[0]
    assert "https://repo-default.voidlinux.org" not in vm.candidates("")
