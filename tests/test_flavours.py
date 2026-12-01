# SPDX-License-Identifier: Unlicense
"""Flavours: the systems a headset's install can build, its question and the field that takes one of several."""

import io
import unittest

from overpressure import headset, install


class FlavoursOfTests(unittest.TestCase):
    def test_a_headset_json_without_flavours_offers_steamos_alone(self):
        self.assertEqual(headset.flavours_of({}), (headset.STEAMOS,))
        self.assertEqual(headset.flavours_of({"flavours": "steamos"}), (headset.STEAMOS,))  # not a list

    def test_its_flavours_keep_their_order_and_an_unknown_one_is_left_out(self):
        data = {"flavours": ["overpressure-os", "newer", "steamos"]}
        self.assertEqual(headset.flavours_of(data), (headset.OVERPRESSURE_OS, headset.STEAMOS))
        self.assertEqual(headset.flavours_of({"flavours": ["newer"]}), (headset.STEAMOS,))

    def test_overpressure_os_is_offered_but_cannot_be_installed_yet(self):
        self.assertTrue(headset.STEAMOS.available)
        self.assertFalse(headset.OVERPRESSURE_OS.available)
        self.assertEqual((headset.STEAMOS.name, headset.OVERPRESSURE_OS.name), ("SteamOS", "overpressure OS"))


class FlavourAskTests(unittest.TestCase):
    both = (headset.STEAMOS, headset.OVERPRESSURE_OS)

    def test_one_flavour_asks_nothing(self):
        self.assertIsNone(install.flavour_ask((headset.STEAMOS,)))
        self.assertEqual(install.chosen_flavour((headset.STEAMOS,), {}), "steamos")

    def test_the_question_shows_every_flavour_and_which_can_be_chosen(self):
        ask = install.flavour_ask(self.both)
        assert ask is not None
        field = ask.event()["fields"][0]
        self.assertEqual(field["name"], install.FLAVOUR)
        self.assertTrue(field["optional"])  # it always has an answer: the first available one
        self.assertEqual(
            [(o["value"], o["label"], o["available"], o["note"]) for o in field["options"]],
            [("steamos", "SteamOS", True, ""), ("overpressure-os", "overpressure OS", False, "Not available yet")],
        )

    def test_the_owners_choice_is_taken(self):
        other = headset.Flavour("other", "Other", "Another system.")
        self.assertEqual(install.chosen_flavour((headset.STEAMOS, other), {install.FLAVOUR: "other"}), "other")

    def test_an_answer_that_cannot_be_chosen_takes_the_first_available_one(self):
        self.assertEqual(install.chosen_flavour(self.both, {install.FLAVOUR: "steamos"}), "steamos")
        self.assertEqual(install.chosen_flavour(self.both, {install.FLAVOUR: "overpressure-os"}), "steamos")
        self.assertEqual(install.chosen_flavour(self.both, {install.FLAVOUR: "nonsense"}), "steamos")
        self.assertEqual(install.chosen_flavour(self.both, {}), "steamos")

    def test_the_terminal_takes_a_number_and_enter_takes_the_first_available(self):
        ask = install.flavour_ask(self.both)
        assert ask is not None
        typed = iter(["2", "3", "1"])
        out = io.StringIO()
        answer = install.TextUI(out=out, read=lambda _prompt: next(typed)).answer(ask)
        self.assertEqual(answer, {"accepted": True, "values": {install.FLAVOUR: "steamos"}})
        self.assertIn("2. overpressure OS (Not available yet)", out.getvalue())
        self.assertEqual(out.getvalue().count("cannot be chosen"), 2)  # 2 is not available, 3 is none
        answer = install.TextUI(out=io.StringIO(), read=lambda _prompt: "").answer(ask)
        self.assertEqual(answer, {"accepted": True, "values": {install.FLAVOUR: "steamos"}})


class OptionFieldsTests(unittest.TestCase):
    def test_the_terminal_asks_the_chosen_options_own_fields(self):
        key = install.Field("file", "Key file", path=True)
        options = (
            install.Option("a", "With a key", fields=(key,)),
            install.Option("b", "By hand"),
        )
        ask = install.Ask("way", "form", "Way", "How.", fields=(install.Field("way", "Way", options=options),))
        typed = iter(["1", "C:/keys/id"])
        answer = install.TextUI(out=io.StringIO(), read=lambda _prompt: next(typed)).answer(ask)
        self.assertEqual(answer, {"accepted": True, "values": {"way": "a", "file": "C:/keys/id"}})
        typed = iter(["2"])
        answer = install.TextUI(out=io.StringIO(), read=lambda _prompt: next(typed)).answer(ask)
        self.assertEqual(answer, {"accepted": True, "values": {"way": "b"}})
        self.assertEqual([f.name for f in ask.needed({"way": "a"})], ["file"])
        self.assertEqual(ask.event()["fields"][0]["options"][0]["fields"][0]["path"], True)


if __name__ == "__main__":
    unittest.main()
