"""De quién es cada dominio, en lenguaje claro. Lo que no está aquí se enseña con su dominio, sin inventar."""

# Terminaciones de dos piezas más corrientes: «algo.co.uk» es un dominio principal, no «co.uk».
_DOBLES = {f"{a}.{b}" for a, bs in {
    "com": ("es", "cn", "tw", "br", "mx", "ar", "tr", "hk", "sg", "au", "my", "ph", "vn", "ua", "pl", "co", "pe"),
    "co": ("uk", "jp", "kr", "nz", "za", "in", "il", "id", "th"),
    "net": ("cn", "tw", "au", "br"), "org": ("uk", "es", "cn", "au"), "gob": ("es", "mx", "ar"), "nom": ("es",),
    "ne": ("jp", "kr"), "or": ("jp", "kr"), "gov": ("uk", "cn", "au"), "ac": ("uk", "jp", "cn"),
}.items() for b in bs}

# empresa, para qué, es infraestructura (la usa cualquier aparato: hora, nubes, certificados)
_TABLA = [
    ("Samsung", "Actualizaciones, cuenta y tienda", False,
     "samsung.com samsungcloudsolution.com samsungcloudsolution.net samsungcloud.com samsungelectronics.com "
     "samsungosp.com samsungapps.com samsungqbe.com samsungiotcloud.com samsungcloudcdn.com smartthings.com samsungotn.net"),
    ("Samsung · publicidad", "Anuncios y medición de lo que se ve", False, "samsungads.com samsungacr.com"),
    ("LG", "Actualizaciones, cuenta y tienda", False, "lge.com lgtvsdp.com lgsmartad.com lgthinq.com lgappstv.com"),
    ("Sony", "Tele, consola y cuenta", False, "sony.com sony.net playstation.com playstation.net sonyentertainmentnetwork.com"),
    ("Apple", "iCloud, música, avisos y actualizaciones", False,
     "apple.com icloud.com icloud-content.com mzstatic.com apple-dns.net cdn-apple.com aaplimg.com me.com apple.news"),
    ("Google", "Búsqueda, vídeo, cuenta y servicios", False,
     "google.com googleapis.com gstatic.com googleusercontent.com googlevideo.com youtube.com ytimg.com ggpht.com "
     "google.es gvt1.com gvt2.com gvt3.com android.com nest.com chromecast.com withgoogle.com youtube-nocookie.com"),
    ("Google · publicidad y medición", "Anuncios y estadísticas", False,
     "doubleclick.net googlesyndication.com googleadservices.com google-analytics.com googletagmanager.com "
     "app-measurement.com crashlytics.com googletagservices.com app-ads-services.com app-analytics-services.com"),
    ("Amazon", "Tienda, vídeo y Alexa", False,
     "amazon.com amazon.es amazonvideo.com media-amazon.com ssl-images-amazon.com primevideo.com aiv-cdn.net aiv-delivery.net "
     "amazonalexa.com ring.com"),
    ("Amazon · publicidad", "Anuncios", False, "amazon-adsystem.com"),
    ("Netflix", "Vídeo", False, "netflix.com netflix.net nflxvideo.net nflximg.net nflxso.net nflxext.com"),
    ("Disney+", "Vídeo", False, "disneyplus.com disney-plus.net dssott.com bamgrid.com disney.com"),
    ("Max", "Vídeo", False, "max.com hbomax.com hbo.com discomax.com"),
    ("Movistar", "Vídeo", False, "movistarplus.es movistar.es telefonica.com"),
    ("RTVE", "Vídeo", False, "rtve.es"), ("Atresmedia", "Vídeo", False, "atresplayer.com atresmedia.com antena3.com"),
    ("Mediaset", "Vídeo", False, "mitele.es mediaset.es telecinco.es"), ("DAZN", "Vídeo", False, "dazn.com dazn-api.com"),
    ("Filmin", "Vídeo", False, "filmin.es"), ("Plex", "Tu biblioteca de vídeo", False, "plex.tv plex.direct plexapp.com"),
    ("Spotify", "Música", False, "spotify.com scdn.co spotifycdn.com pscdn.co"),
    ("Sonos", "Altavoces", False, "sonos.com sonos-int.com"),
    ("Tidal", "Música", False, "tidal.com"), ("TuneIn", "Radio", False, "tunein.com radiotime.com"),
    ("Philips Hue", "Luces", False, "meethue.com philips-hue.com signify.com meethue.net"),
    ("IKEA", "Luces y sensores", False, "ikea.com ikea.net"),
    ("Aqara", "Sensores y cámaras", False, "aqara.com aqara.cn lumiunited.com"),
    ("Xiaomi", "Aparatos y su app", False, "xiaomi.com mi.com miui.com xiaomi.net miwifi.com io.mi.com"),
    ("Roborock", "El robot y su app", False, "roborock.com rrdiscovery.com roborock.cn"),
    ("iRobot", "El robot y su app", False, "irobot.com irobotapi.com"),
    ("Dreame", "El robot y su app", False, "dreame.tech dreame-tech.com"), ("Ecovacs", "El robot y su app", False, "ecovacs.com ecouser.net"),
    ("Tuya", "Aparatos de muchas marcas y su app", False,
     "tuya.com tuyaeu.com tuyaus.com tuyacn.com tuya-inc.com iotbing.com wgine.com"),
    ("SwitchBot", "Aparatos y su app", False, "switch-bot.com switchbot.jp"),
    ("Shelly", "Enchufes y relés", False, "shelly.cloud shelly.com allterco.com"),
    ("Meross", "Enchufes", False, "meross.com"), ("Eve", "Sensores y enchufes", False, "evehome.com"),
    ("Nanoleaf", "Luces", False, "nanoleaf.me"), ("LIFX", "Luces", False, "lifx.com lifx.co"),
    ("TP-Link", "Router, enchufes y cámaras", False, "tp-link.com tplinkcloud.com tplinkdns.com tplinknbu.com tplinkra.com"),
    ("Netatmo", "Clima y cámaras", False, "netatmo.com netatmo.net"), ("Tado", "Clima", False, "tado.com"),
    ("Vaillant", "Calefacción", False, "vaillant.com vaillant-group.com myvaillant.com"),
    ("Daikin", "Aire acondicionado", False, "daikin.eu daikineurope.com onecta.daikineurope.com"),
    ("Mitsubishi Electric", "Aire acondicionado", False, "melcloud.com"),
    ("Midea", "Aire y deshumidificadores", False, "midea.com appsmb.com msmartlife.com"),
    ("De'Longhi", "Aparatos de casa", False, "delonghi.com delonghigroup.com"),
    ("Bosch y Siemens", "Electrodomésticos", False, "home-connect.com bosch.com bsh-group.com siemens.com"),
    ("Miele", "Electrodomésticos", False, "miele.com"), ("Dyson", "Aparatos de casa", False, "dyson.com dyson.cloud"),
    ("Eufy", "Cámaras y robot", False, "eufylife.com eufy.com anker.com"), ("Arlo", "Cámaras", False, "arlo.com arloxcld.com"),
    ("Reolink", "Cámaras", False, "reolink.com"), ("Ezviz", "Cámaras", False, "ezvizlife.com ezviz.com hik-connect.com"),
    ("Logitech", "Cámaras y mandos", False, "logitech.com logi.com"), ("Yeelight", "Luces", False, "yeelight.com"),
    ("Espressif", "Chip wifi de muchos aparatos", False, "espressif.com espressif.cn"),
    ("Home Assistant", "El servidor de casa", False, "home-assistant.io nabucasa.com"),
    ("HP", "Impresora y ordenador", False, "hp.com hpconnected.com hpsmart.com"), ("Epson", "Impresora", False, "epson.com epson.net"),
    ("Canon", "Impresora", False, "canon.com canon-europe.com"), ("Brother", "Impresora", False, "brother.com"),
    ("Microsoft", "Windows, Office y Xbox", False,
     "microsoft.com live.com office.com office365.com windows.com windowsupdate.com xboxlive.com msn.com bing.com skype.com"),
    ("Nintendo", "Consola", False, "nintendo.com nintendo.net nintendo.es nintendowifi.net"),
    ("Steam", "Juegos", False, "steampowered.com steamcontent.com steamstatic.com"),
    ("Meta", "Facebook, Instagram y WhatsApp", False, "facebook.com fbcdn.net facebook.net instagram.com whatsapp.net whatsapp.com"),
    ("TikTok", "Vídeo", False, "tiktok.com tiktokv.com tiktokcdn.com byteoversea.com ibytedtos.com"),
    ("Roku", "Tele", False, "roku.com"), ("Rakuten", "Vídeo", False, "rakuten.tv wuaki.tv"),
    ("Comscore", "Mide audiencias", False, "scorecardresearch.com"), ("Nielsen", "Mide audiencias", False, "imrworldwide.com nielsen.com"),
    ("Criteo", "Anuncios", False, "criteo.com criteo.net"), ("Freewheel", "Anuncios en la tele", False, "fwmrm.net"),
    ("Conviva", "Mide la calidad del vídeo", False, "conviva.com"), ("Sentry", "Avisos de fallos de las apps", False, "sentry.io"),
    ("Amazon (nube)", "Servidores que alquilan muchas marcas", True, "amazonaws.com cloudfront.net awsglobalaccelerator.com amazontrust.com"),
    ("Microsoft (nube)", "Servidores que alquilan muchas marcas", True,
     "azure.com azure-devices.net azure-devices-provisioning.net azureedge.net azurewebsites.net trafficmanager.net windows.net msedge.net"),
    ("Google (nube)", "Servidores que alquilan muchas marcas", True, "cloudfunctions.net run.app appspot.com firebaseio.com goog"),
    ("Alibaba (nube)", "Servidores que alquilan muchas marcas", True, "aliyuncs.com aliyun.com alicdn.com"),
    ("Akamai", "Reparte contenido de otras empresas", True, "akamai.net akamaiedge.net akamaized.net akamaihd.net edgekey.net edgesuite.net akadns.net"),
    ("Cloudflare", "Reparte contenido de otras empresas", True, "cloudflare.com cloudflare.net cloudflare-dns.com"),
    ("Fastly", "Reparte contenido de otras empresas", True, "fastly.net fastlylb.net"),
    ("Hora de internet", "Poner el reloj en hora", True, "ntp.org nist.gov ntp-servers.net time.gov"),
    ("Certificados", "Comprobar que una web es quien dice ser", True,
     "digicert.com lencr.org letsencrypt.org globalsign.com sectigo.com usertrust.com verisign.com entrust.net pki.goog"),
    ("Prueba de conexión", "Mirar si hay internet", True, "example.com msftconnecttest.com msftncsi.com"),
]
_DE = {d: (empresa, para, infra) for empresa, para, infra, dominios in _TABLA for d in dominios.split()}


def principal(nombre: str) -> str | None:
    """«a.b.samsung.com.» → «samsung.com». None si es de casa (sin punto, .local, búsquedas inversas…)."""
    piezas = [p for p in nombre.strip().rstrip(".").lower().split(".") if p]
    if len(piezas) < 2 or piezas[-1] in ("arpa", "local", "lan", "home", "internal", "localhost", "invalid", "test"):
        return None
    n = 3 if ".".join(piezas[-2:]) in _DOBLES else 2
    return ".".join(piezas[-n:]) if len(piezas) >= n else None


def de(dominio: str) -> tuple[str, str, bool] | None:
    """Empresa, para qué, e infraestructura; None si no se sabe."""
    return _DE.get(dominio)
