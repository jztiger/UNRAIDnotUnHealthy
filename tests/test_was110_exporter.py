import importlib.util
import pathlib
import unittest

path = pathlib.Path(__file__).resolve().parent.parent / "pi" / "was110_exporter.py"
spec = importlib.util.spec_from_file_location("was110_exporter", path)
exporter = importlib.util.module_from_spec(spec)
spec.loader.exec_module(exporter)

READING = {"cpu1_tempC": 55.43, "cpu2_tempC": 53.27, "module_voltage": 3.28, "optic_tempC": 37.61,
           "ploam_state": 11, "rx_power_dBm": -40.0, "tx_bias_mA": 0.0, "tx_power_dBm": -40.0}


class RenderTest(unittest.TestCase):
    def test_reading(self):
        lines = exporter.render(READING).splitlines()
        for want in ("was110_up 1", 'was110_cpu_temperature_celsius{sensor="cpu1"} 55.43',
                     'was110_cpu_temperature_celsius{sensor="cpu2"} 53.27',
                     "was110_optic_temperature_celsius 37.61", "was110_ploam_state 11",
                     "was110_tx_bias_milliamps 0.0"):
            self.assertIn(want, lines)
        self.assertEqual(sum(l.startswith("# TYPE was110_cpu") for l in lines), 1)

    def test_unreachable_reports_down_without_stale_values(self):
        lines = [l for l in exporter.render(None).splitlines() if not l.startswith("#")]
        self.assertEqual(lines, ["was110_up 0"])

    def test_bad_values_are_skipped(self):
        text = exporter.render({"cpu1_tempC": None, "optic_tempC": "n/a", "ploam_state": 51})
        self.assertNotIn("temperature", text)
        self.assertIn("was110_ploam_state 51", text)


if __name__ == "__main__":
    unittest.main()
