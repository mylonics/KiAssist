"""Which sites KiAssist loads datasheets from without asking the user.

Only makers of parts and distributors that sell for them.  Collections of
scans, search engines for datasheets and places where anybody can upload a file
are left out on purpose: what they have may be old, changed or of another part.
A site that is missing here is no problem, the user is asked about it.
"""

from __future__ import annotations

import re
from typing import Any
from urllib.parse import urlsplit

_MAKERS = """
    abracon.com adestotech.com advanced-monolithic.com akm.com alliancememory.com allegromicro.com alpsalpine.com
    altera.com amd.com ams.com ams-osram.com amphenol.com amphenol-cs.com analog.com aosmd.com apem.com arduino.cc
    atmel.com avagotech.com belfuse.com bosch-sensortec.com bourns.com broadcom.com centralsemi.com cirrus.com
    ckswitches.com coilcraft.com comchiptech.com cree-led.com cui.com cypress.com diodes.com diotec.com ecsxtal.com
    efinixinc.com epc-co.com epson.biz espressif.com everlight.com everspin.com exar.com findernet.com foxonline.com
    freescale.com ftdichip.com gigadevice.com golledge.com gowinsemi.com hamamatsu.com harting.com heraeus.com
    hirose.com holtek.com honeywell.com hongfa.com hoperf.com idt.com infineon.com intel.com intersil.com
    invensense.com iqdfrequencyproducts.com irf.com issi.com ixys.com jae.com johansontechnology.com jst.com
    jst-mfg.com kemet.com keyelco.com kingbright.com kingbrightusa.com knowles.com koaspeer.com
    kyocera-avx.com latticesemi.com lem.com linear.com littelfuse.com liteon.com lumissil.com macom.com macronix.com
    maximintegrated.com maxlinear.com mccsemi.com meanwell.com meanwellusa.com melexis.com memsic.com
    microchip.com microcrystal.com micron.com microsemi.com minicircuits.com molex.com monolithicpower.com murata.com
    neutrik.com newhavendisplay.com nexperia.com nichicon.co.jp nkkswitches.com nordicsemi.com nxp.com omron.com
    onsemi.cn onsemi.com osram.com panasonic.com phoenixcontact.com power.com powerint.com pulseelectronics.com
    qorvo.com quectel.com raspberrypi.com raspberrypi.org raytac.com recom-power.com renesas.com richtek.com rohm.com
    rohm.de samsungsem.com samtec.com sanken-ele.co.jp schaffner.com semicon-storage.com semtech.com sensirion.com
    silabs.com sitime.com skyworksinc.com st.com standexelectronics.com susumu.co.jp taiwansemi.com tdk.com te.com
    telit.com thatcorp.com ti.com ti.com.cn torexsemi.com toshiba.com tracopower.com trinamic.com txccorp.com
    u-blox.com vishay.com wago.com wch.cn wch-ic.com we-online.com we-online.de winbond.com wiznet.io wolfspeed.com
    xilinx.com xppower.com yageo.com zilog.com
"""

#: Octopart is none, but it only keeps copies of what makers and distributors publish.
_DISTRIBUTORS = """
    adafruit.com arrow.com avnet.com cdn-reichelt.de conrad.com digikey.at digikey.ca digikey.ch digikey.co.uk
    digikey.com digikey.de digikey.es digikey.fr digikey.it element14.com farnell.com futureelectronics.com
    jlcpcb.com lcsc.com mouser.at mouser.ca mouser.ch mouser.co.uk mouser.com mouser.de mouser.es mouser.fr mouser.it
    newark.com octopart.com pololu.com reichelt.com reichelt.de rs-online.com seeedstudio.com sparkfun.com szlcsc.com
    tme.eu ttiinc.com
"""

KNOWN_SITES = frozenset(f"{_MAKERS} {_DISTRIBUTORS}".split())

#: Parts of these sites where anybody can post a file.
_FORUMS = {"community", "e2e", "ez", "forum", "forums"}


def address_of(source: Any) -> str:
    """Return the web address that *source* is, or ``""`` for a part, a file or anything else."""
    text = str(source).strip().strip('"<>')
    if re.match(r"www\.[\w-]+\.\S+$", text, re.IGNORECASE):  # as people write it into a field
        text = f"https://{text}"
    try:
        return text if urlsplit(text).scheme.lower() in ("http", "https") else ""
    except ValueError:
        return ""


def site_of(address: str) -> str:
    try:
        return (urlsplit(address).hostname or "").rstrip(".")
    except ValueError:
        return ""


def is_known(address: str) -> bool:
    """Say if *address* belongs to a maker or a distributor in the list."""
    names = site_of(address).split(".")
    if _FORUMS & set(names[:-2]):
        return False
    return any(".".join(names[start:]) in KNOWN_SITES for start in range(len(names) - 1))


#: How a maker is called when its site has another name.
_CALLED = {"texas", "stmicroelectronics", "maxim", "alpha", "silicon", "central", "monolithic", "advanced", "wurth", "würth", "te"}


def is_maker(name: str) -> bool:
    """Say if *name*, such as ``"Diodes Incorporated"``, is one of the makers in the list."""
    first = re.match(r"\w+", name.strip().lower())
    if not first:
        return False
    # "ST(Semtech)" is not STMicroelectronics, so two letters are not enough.
    return first[0] in _CALLED or len(first[0]) > 2 and first[0] in {site.split(".")[0] for site in _MAKERS.split()}
