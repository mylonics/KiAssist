"""The pins of a firmware against those of the schematic."""

from __future__ import annotations

from pathlib import Path
from typing import Dict, List

import pytest

from kiassist_utils.kicad.circuit import Circuit, Part, Pin
from kiassist_utils.kicad.firmware_pins import Use, find_firmware, find_uses, firmware_check, gpio_named
from kiassist_utils.kicad.session import KiCadError


def _circuit(value: str, pins: Dict[str, str], reference: str = "U1") -> Circuit:
    """A controller with *pins*, names and nets, and a connector at the other end of each net."""
    nets = [net for net in dict.fromkeys(pins.values()) if net]
    return Circuit([
        Part(reference, value=value, pins=[Pin(reference, str(n), name, net=net) for n, (name, net) in enumerate(pins.items(), 1)]),
        Part("J1", pins=[Pin("J1", str(n), net=net) for n, net in enumerate(nets, 1) if not net.startswith("alone")]),
    ])


def _files(folder: Path, **files: str) -> Path:
    for name, text in files.items():
        path = folder / name.replace("__", "/").replace("_dot_", ".")
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
    return folder


def _found(folder: Path) -> List[tuple]:
    return sorted((use.gpio, use.said, use.where) for use in find_uses(folder)[0])


@pytest.mark.parametrize(("name", "gpio"), [
    ("PA9", "PA9"), ("pb_03", "PB3"), ("P0.06", "P0.06"), ("P1_1", "P1.01"), ("IO5", "GPIO5"), ("GP17", "GPIO17"), ("GPIO_4", "GPIO4"),
    ("PAD", ""), ("VDD", ""), ("IO", ""), ("P5", ""),
])
def test_names(name, gpio):
    assert gpio_named(name) == gpio


def test_cubemx(tmp_path):
    _files(tmp_path, app_dot_ioc=(
        "Mcu.UserName=STM32F411CEUx\nPA9.Signal=USART1_TX\nPA5.GPIO_Label=STATUS_LED [green]\nPA5.Signal=GPIO_Output\n"
        "PA13\\ (JTMS/SWDIO).Signal=SYS_JTMS-SWDIO\nVP_SYS_VS_Systick.Signal=SYS_VS_Systick\n"
    ), Core__Inc__main_dot_h="#define BTN_Pin GPIO_PIN_13\n#define BTN_GPIO_Port GPIOC\n", Drivers__hal_dot_h="#define LED_PIN PA1\n")
    assert _found(tmp_path) == sorted([
        ("PC13", "BTN", "Core/Inc/main.h:1"), ("PA5", "STATUS_LED", "app.ioc:3"), ("PA9", "USART1_TX", "app.ioc:2"),
        ("PA13", "JTMS-SWDIO", "app.ioc:5"),
    ])


def test_devicetree(tmp_path):
    _files(tmp_path, boards__own_dot_overlay="""
/ {
	leds {
		compatible = "gpio-leds";
		led0: led_0 { gpios = <&gpio0 13 GPIO_ACTIVE_LOW>; };  // &gpio0 99
	};
};
&uart0_default {
	group1 {
		psels = <NRF_PSEL(UART_TX, 0, 6)>,
			<NRF_PSEL(UART_RX, 1, 8)>;
	};
};
&spi1 {
	cs-gpios = <&gpio1 4 GPIO_ACTIVE_LOW>, <&gpio1 5 GPIO_ACTIVE_LOW>;
	radio@0 { reset-gpios = <&gpio0 2 0>; };
};
&spi2 {
	status = "disabled";
	cs-gpios = <&gpio1 9 GPIO_ACTIVE_LOW>;
};
""", stm_dot_dts="&usart1 {\n\tpinctrl-0 = <&usart1_tx_pa9 &usart1_rx_pa10>;\n};\n&i2c0 {\n\tpinmux = <I2C0_SDA_GPIO21>;\n};\n")
    assert _found(tmp_path) == sorted([
        ("&0.13", "led0", "boards/own.overlay:5"), ("P0.06", "UART_TX", "boards/own.overlay:10"),
        ("P1.08", "UART_RX", "boards/own.overlay:10"), ("&1.4", "spi1_cs_0", "boards/own.overlay:15"),
        ("&1.5", "spi1_cs_1", "boards/own.overlay:15"), ("&0.2", "radio_reset", "boards/own.overlay:16"),
        ("PA9", "USART1_TX", "stm.dts:2"), ("PA10", "USART1_RX", "stm.dts:2"), ("GPIO21", "I2C0_SDA", "stm.dts:5"),
    ])


def test_code(tmp_path):
    _files(tmp_path, main_dot_cpp="""
#define LED_PIN 13
#define RETRIES 3
#define SDA_GPIO GPIO_NUM_21
#define RST NRF_GPIO_PIN_MAP(0, 18)
/* #define OLD_PIN 9 */
const int buttonPin = 4;
constexpr gpio_num_t kReset{GPIO_NUM_7};
static const uint8_t retries = 5;
i2c_config_t c = { .sda_io_num = 21, .clk_speed = 40 };
#define SENSE_PIN A0
#define ENC PB_4
""", boot_dot_py="led = Pin(25, Pin.OUT)\nx = 5\n", sdkconfig_dot_defaults="CONFIG_BLINK_GPIO=8\nCONFIG_FREERTOS_HZ=10\n")
    assert _found(tmp_path) == sorted([
        ("#25", "led", "boot.py:1"), ("#13", "LED_PIN", "main.cpp:2"), ("GPIO21", "SDA_GPIO", "main.cpp:4"),
        ("P0.18", "RST", "main.cpp:5"), ("#4", "buttonPin", "main.cpp:7"), ("GPIO7", "kReset", "main.cpp:8"),
        ("#21", "sda_io_num", "main.cpp:10"), ("#A0", "SENSE_PIN", "main.cpp:11"), ("PB4", "ENC", "main.cpp:12"),
        ("#8", "BLINK_GPIO", "sdkconfig.defaults:1"),
    ])


def test_compare(tmp_path):
    circuit = _circuit("ESP32-S3", {
        "IO1": "/STATUS_LED", "IO2": "/ERROR_LED", "IO3": "/SCL", "IO4": "/SDA", "TXD0/IO5": "/GPS_RX", "IO6": "/GPS_TX", "IO7": "",
        "IO8": "/VSENSE", "IO9": "/BUZZER", "IO10": "Net-(R1-Pad1)", "GND": "GND",
    })
    _files(tmp_path, pins_dot_h="""#define ERROR_LED_PIN 1
#define I2C_SDA_PIN 3
#define GPS_TX_PIN 5
#define GPS_RX_PIN 6
#define FAN_PIN 7
#define VSENSE_PIN 8
#define RELAY_PIN 10
#define MOTOR_PIN 44
""")
    found = firmware_check(circuit, tmp_path)
    assert (found["controller"], found["result"], found["files"]) == ("U1", "differs", ["pins.h"])
    assert found["wrong"] == [
        "The firmware uses GPIO1 (pin 1) for ERROR_LED_PIN (pins.h:1), but it is on /STATUS_LED in the schematic. "
        "/ERROR_LED is on GPIO2 (pin 2).",
        "The firmware uses GPIO3 (pin 3) for I2C_SDA_PIN (pins.h:2), but it is on /SCL in the schematic. /SDA is on GPIO4 (pin 4).",
        "The firmware uses GPIO7 (pin 7) for FAN_PIN (pins.h:5), but nothing is connected to it in the schematic.",
    ]
    assert len(found["unclear"]) == 3 and "named after the other chip" in found["unclear"][0] and "GPIO44" in found["unclear"][2]
    assert [line["firmware"] for line in found["same"]] == ["VSENSE_PIN"]
    assert found["names_have_nothing_in_common"] == [
        {"gpio": "GPIO10", "pin": "10", "firmware": "RELAY_PIN", "net": "Net-(R1-Pad1)", "at": "pins.h:7"},
    ]
    assert [line["net"] for line in found["connected_but_not_in_the_firmware"]] == ["/ERROR_LED", "/SDA", "/BUZZER"]


def test_one_of_several_jobs_is_enough(tmp_path):
    _files(tmp_path, a_dot_dts="&a {\n\tpinctrl-0 = <&i2c1_sda_pb7 &spi1_mosi_pb7 &i2c2_scl_pb7 &usart1_tx_pb6>;\n};\n")
    circuit = _circuit("STM32", {"PB7": "/SDA", "PB6": "/UART_TX", "PB5": "/X", "PB4": "/Y"})
    found = firmware_check(circuit, tmp_path)
    assert found["result"] == "matches" and [line["gpio"] for line in found["same"]] == ["PB6", "PB7"]


def test_ports_of_a_devicetree(tmp_path):
    _files(tmp_path, a_dot_overlay="&spi1 {\n\tcs-gpios = <&gpio1 4 0>;\n};\n")
    nordic = _circuit("nRF52840", {"P0.04": "/X", "P1.04/AIN2": "/SPI1_CS", "P0.05": "/A", "P0.06": "/B"})
    assert firmware_check(nordic, tmp_path)["same"][0]["gpio"] == "P1.04"
    esp = _circuit("ESP32", {"IO4": "/X", "IO36": "/SPI1_CS", "IO5": "/A", "IO6": "/B"})
    assert firmware_check(esp, tmp_path)["same"][0]["gpio"] == "GPIO36"


def test_bare_numbers(tmp_path):
    _files(tmp_path, a_dot_ino="const int ledPin = 13;\n#define POT_PIN A0\n")
    pins = {"PB5": "/LED", "PC0": "/POT", "PD0": "/A", "PD1": "/B"}
    uno = firmware_check(_circuit("ATmega328P-AU", pins), tmp_path)
    assert [line["gpio"] for line in uno["same"]] == ["PB5", "PC0"] and uno["result"] == "matches"
    assert "Arduino Uno" in uno["numbers"]
    # The cores of this one count in two directions.
    other = firmware_check(_circuit("ATtiny84A", pins), tmp_path)
    assert other["not_understood"] == ["a.ino:1: ledPin = 13", "a.ino:2: POT_PIN = A0"] and not other["same"]
    assert other["result"] == "nothing was compared" and "numbers" not in other
    (tmp_path / "a.ino").write_text("#define LED_PIN 1\n#define FAN_PIN PB0\n#define KEY_PIN 77\n", encoding="utf-8")
    pins = {"PB1": "/LED", "PB0": "/FAN", "PB3": "/A", "PB4": "/B"}
    some = firmware_check(_circuit("ATtiny85-20S", pins), tmp_path)
    assert len(some["same"]) == 2 and some["result"] == "only a part was compared"


@pytest.mark.parametrize(("controller", "number", "gpio"), [
    ("ATtiny85-20S", "A1", "PB2"), ("ATmega32U4-AU", "13", "PC7"), ("ATmega32U4-AU", "A5", "PF0"), ("ATmega2560-16AU", "13", "PB7"),
    ("ATmega2560-16AU", "53", "PB0"), ("ATmega2560-16AU", "A15", "PK7"), ("ATmega328P", "19", "PC5"),
])
def test_numbers_of_an_arduino(tmp_path, controller, number, gpio):
    _files(tmp_path, a_dot_ino=f"#define LED_PIN {number}\n")
    pins = {"PA0": "/A", "PA1": "/B", "PA2": "/C", gpio: "/LED"}
    assert [line["gpio"] for line in firmware_check(_circuit(controller, pins), tmp_path)["same"]] == [gpio]


def test_which_controller(tmp_path):
    _files(tmp_path, a_dot_h="#define LED_PIN PA1\n")
    pins = {"PA1": "/LED", "PA2": "/A", "PA3": "/B", "PA4": "/C"}
    two = Circuit([*_circuit("STM32", pins).parts.values(), *_circuit("STM32", pins, "U2").parts.values()])
    with pytest.raises(KiCadError, match="several controllers: U1, U2"):
        firmware_check(two, tmp_path)
    assert firmware_check(two, tmp_path / "a.h", "U2")["controller"] == "U2"
    with pytest.raises(KiCadError, match="J1 names no pin"):
        firmware_check(two, tmp_path, "J1")
    with pytest.raises(KiCadError, match="no part U7"):
        firmware_check(two, tmp_path, "U7")
    with pytest.raises(KiCadError, match="There is no firmware at"):
        firmware_check(two, tmp_path / "nothing", "U2")
    (tmp_path / "a.h").write_text("int x;", encoding="utf-8")
    with pytest.raises(KiCadError, match="No pins were found"):
        firmware_check(two, tmp_path, "U2")


def test_a_use_in_words():
    assert Use("PA1", "LED", "", "a.h", 3).where == "a.h:3"
    assert Use("PA1", "TX", "TX", "a.h", 3).said == "TX"


def test_firmware_that_is_looked_for_in_the_wrong_place(tmp_path):
    (tmp_path / "firmware").mkdir()
    (tmp_path / "firmware" / "main.c").write_text("int main(void) {}", encoding="utf-8")
    (tmp_path / "board.kicad_pro").write_text("{}", encoding="utf-8")
    project = tmp_path / "board.kicad_pro"
    assert find_firmware(project, str(tmp_path / "elsewhere" / "firmware")) == tmp_path / "firmware"
    with pytest.raises(KiCadError, match="these have code: firmware"):
        find_firmware(project, str(tmp_path / "elsewhere" / "source"))
