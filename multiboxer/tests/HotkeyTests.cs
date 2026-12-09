using System.Linq;
using AlbionMultiboxer;

namespace Multiboxer.Tests
{
    public static class HotkeyTests
    {
        public static void ParsesModifiersAndKeys()
        {
            Assert.True(Hotkeys.TryParse("Ctrl+Alt+1", out var a), "Ctrl+Alt+1 parses");
            Assert.Equal(HotkeyModifiers.Ctrl | HotkeyModifiers.Alt, a.Modifiers, "Ctrl+Alt modifiers");
            Assert.Equal(0x31, a.VirtualKey, "VK for 1");

            Assert.True(Hotkeys.TryParse("Ctrl+Alt+PageDown", out var b), "PageDown parses");
            Assert.Equal(0x22, b.VirtualKey, "VK_NEXT");
            Assert.True(Hotkeys.TryParse("Shift+F9", out var c), "Shift+F9 parses");
            Assert.Equal(HotkeyModifiers.Shift, c.Modifiers, "Shift modifier");
            Assert.Equal(0x78, c.VirtualKey, "VK_F9");
            Assert.True(Hotkeys.TryParse("Win+Home", out var d), "Win+Home parses");
            Assert.Equal(HotkeyModifiers.Win, d.Modifiers, "Win modifier");
            Assert.Equal(0x24, d.VirtualKey, "VK_HOME");
            Assert.True(Hotkeys.TryParse("Alt+F24", out var e), "F24 parses");
            Assert.Equal(0x87, e.VirtualKey, "VK_F24");
            Assert.True(Hotkeys.TryParse("Ctrl+Shift+End", out var f), "End parses");
            Assert.Equal(0x23, f.VirtualKey, "VK_END");
            Assert.True(Hotkeys.TryParse("Ctrl+PageUp", out var g), "PageUp parses");
            Assert.Equal(0x21, g.VirtualKey, "VK_PRIOR");
        }

        public static void FormatRoundTrip()
        {
            var samples = new[] { "Ctrl+Alt+1", "Ctrl+Alt+9", "Ctrl+Alt+0", "Ctrl+Alt+PageDown", "Ctrl+Alt+PageUp", "Shift+F9",
                "Win+Home", "Ctrl+Shift+End", "Alt+F24", "Ctrl+Alt+Shift+Win+Z", "Alt+A", "Ctrl+F1" };
            foreach (var s in samples)
            {
                Assert.True(Hotkeys.TryParse(s, out var h), s + " parses");
                Assert.Equal(s, Hotkeys.Format(h), "round trip of " + s);
                Assert.True(Hotkeys.TryParse(Hotkeys.Format(h), out var again) && again == h, "format parses back to the same hotkey: " + s);
            }
        }

        public static void ParsingIsLenientAboutCaseSpacesAndOrder()
        {
            Assert.Equal("Ctrl+Alt+Z", Hotkeys.Normalize("ctrl+alt+z"), "lower case");
            Assert.Equal("Ctrl+Alt+PageDown", Hotkeys.Normalize(" Alt + Control + pagedown "), "spaces, alias and order");
            Assert.Equal("Ctrl+Shift+F12", Hotkeys.Normalize("SHIFT+CTRL+f12"), "upper case");
        }

        public static void InvalidStringsRejected()
        {
            var bad = new[] { null, "", "   ", "1", "F9", "Ctrl+", "+1", "Ctrl+Ctrl+1", "Ctrl+Alt+F25", "Ctrl+Alt+F0", "Ctrl+Alt+F01",
                "Hyper+1", "Ctrl+Alt+Space", "Ctrl+Alt+12", "Ctrl+Alt+Tab", "Ctrl+Alt+", "Ctrl+1+Alt", "Ctrl++1", "Ctrl+Alt+PageDownn", "Ctrl+Alt+é" };
            foreach (var s in bad)
                Assert.False(Hotkeys.TryParse(s, out _), "rejects \"" + s + "\"");
        }

        public static void DefaultsMatchSpec()
        {
            var d = Hotkeys.Defaults();
            for (int slot = 1; slot <= 9; slot++)
                Assert.Equal("Ctrl+Alt+" + slot, d[Hotkeys.SlotAction(slot)], "slot " + slot + " default");
            Assert.Equal("Ctrl+Alt+0", d[HotkeyAction.ShowMultiboxer], "show multiboxer default");
            Assert.Equal("Ctrl+Alt+PageDown", d[HotkeyAction.NextClient], "next client default");
            Assert.Equal("Ctrl+Alt+PageUp", d[HotkeyAction.PreviousClient], "previous client default");
            Assert.Equal(12, d.Count, "twelve actions");
            Assert.True(d.Values.All(v => Hotkeys.TryParse(v, out _)), "every default is valid");
            Assert.Equal(12, d.Values.Distinct().Count(), "defaults are distinct");
        }

        public static void ModifierFlagsMatchRegisterHotKey()
        {
            Assert.Equal((int)Native.MOD_ALT, (int)HotkeyModifiers.Alt, "MOD_ALT");
            Assert.Equal((int)Native.MOD_CONTROL, (int)HotkeyModifiers.Ctrl, "MOD_CONTROL");
            Assert.Equal((int)Native.MOD_SHIFT, (int)HotkeyModifiers.Shift, "MOD_SHIFT");
            Assert.Equal((int)Native.MOD_WIN, (int)HotkeyModifiers.Win, "MOD_WIN");
        }
    }
}
