using System;
using System.Collections.Generic;
using System.Text;

namespace AlbionMultiboxer
{
    /// <summary>Values match the RegisterHotKey MOD_* flags.</summary>
    [Flags]
    public enum HotkeyModifiers
    {
        None = 0,
        Alt = 0x1,
        Ctrl = 0x2,
        Shift = 0x4,
        Win = 0x8,
    }

    /// <summary>The global actions a hotkey can trigger.</summary>
    public enum HotkeyAction
    {
        Slot1 = 1,
        Slot2,
        Slot3,
        Slot4,
        Slot5,
        Slot6,
        Slot7,
        Slot8,
        Slot9,
        ShowMultiboxer,
        NextClient,
        PreviousClient,
    }

    /// <summary>A modifier + key combination such as <c>Ctrl+Alt+1</c>.</summary>
    public readonly struct Hotkey : IEquatable<Hotkey>
    {
        public Hotkey(HotkeyModifiers modifiers, int virtualKey)
        {
            Modifiers = modifiers;
            VirtualKey = virtualKey;
        }

        public HotkeyModifiers Modifiers { get; }

        /// <summary>Win32 virtual-key code.</summary>
        public int VirtualKey { get; }

        public override string ToString() => Hotkeys.Format(this);

        public bool Equals(Hotkey other) => Modifiers == other.Modifiers && VirtualKey == other.VirtualKey;
        public override bool Equals(object? obj) => obj is Hotkey h && Equals(h);
        public override int GetHashCode() => ((int)Modifiers << 16) ^ VirtualKey;
        public static bool operator ==(Hotkey a, Hotkey b) => a.Equals(b);
        public static bool operator !=(Hotkey a, Hotkey b) => !a.Equals(b);
    }

    /// <summary>
    /// Parse and format hotkey strings. Modifiers: Ctrl, Alt, Shift, Win (at least one is required, so a
    /// hotkey never swallows normal typing). Keys: 0–9, A–Z, F1–F24, PageUp, PageDown, Home, End.
    /// </summary>
    public static class Hotkeys
    {
        public const int VK_PRIOR = 0x21;
        public const int VK_NEXT = 0x22;
        public const int VK_END = 0x23;
        public const int VK_HOME = 0x24;
        public const int VK_F1 = 0x70;

        /// <summary>Settings key for each action (stable JSON names).</summary>
        public static string SettingName(HotkeyAction action)
        {
            switch (action)
            {
                case HotkeyAction.ShowMultiboxer: return "show";
                case HotkeyAction.NextClient: return "next";
                case HotkeyAction.PreviousClient: return "previous";
                default: return "slot" + (int)action;
            }
        }

        public static string DisplayName(HotkeyAction action)
        {
            switch (action)
            {
                case HotkeyAction.ShowMultiboxer: return "Show multiboxer";
                case HotkeyAction.NextClient: return "Next client";
                case HotkeyAction.PreviousClient: return "Previous client";
                default: return "Client " + (int)action;
            }
        }

        public static IReadOnlyList<HotkeyAction> AllActions { get; } = (HotkeyAction[])Enum.GetValues(typeof(HotkeyAction));

        public static HotkeyAction SlotAction(int slot) => (HotkeyAction)slot;

        /// <summary>Defaults: slots Ctrl+Alt+1…9, show Ctrl+Alt+0, next Ctrl+Alt+PageDown, previous Ctrl+Alt+PageUp.</summary>
        public static string DefaultString(HotkeyAction action)
        {
            switch (action)
            {
                case HotkeyAction.ShowMultiboxer: return "Ctrl+Alt+0";
                case HotkeyAction.NextClient: return "Ctrl+Alt+PageDown";
                case HotkeyAction.PreviousClient: return "Ctrl+Alt+PageUp";
                default: return "Ctrl+Alt+" + (int)action;
            }
        }

        public static Dictionary<HotkeyAction, string> Defaults()
        {
            var d = new Dictionary<HotkeyAction, string>();
            foreach (var a in AllActions)
                d[a] = DefaultString(a);
            return d;
        }

        public static bool TryParse(string? text, out Hotkey hotkey)
        {
            hotkey = default;
            if (string.IsNullOrWhiteSpace(text))
                return false;
            var parts = text!.Split('+');
            var mods = HotkeyModifiers.None;
            for (int i = 0; i < parts.Length - 1; i++)
            {
                var m = ParseModifier(parts[i].Trim());
                if (m == HotkeyModifiers.None || (mods & m) != 0)
                    return false;
                mods |= m;
            }
            if (mods == HotkeyModifiers.None)
                return false;
            int vk = ParseKey(parts[parts.Length - 1].Trim());
            if (vk == 0)
                return false;
            hotkey = new Hotkey(mods, vk);
            return true;
        }

        public static string Format(Hotkey hotkey)
        {
            var sb = new StringBuilder();
            if ((hotkey.Modifiers & HotkeyModifiers.Ctrl) != 0) sb.Append("Ctrl+");
            if ((hotkey.Modifiers & HotkeyModifiers.Alt) != 0) sb.Append("Alt+");
            if ((hotkey.Modifiers & HotkeyModifiers.Shift) != 0) sb.Append("Shift+");
            if ((hotkey.Modifiers & HotkeyModifiers.Win) != 0) sb.Append("Win+");
            sb.Append(KeyName(hotkey.VirtualKey) ?? "?");
            return sb.ToString();
        }

        /// <summary>Canonical form of a valid hotkey string, or null.</summary>
        public static string? Normalize(string? text) => TryParse(text, out var h) ? Format(h) : null;

        /// <summary>Name of a supported key, or null when the key cannot be used in a hotkey.</summary>
        public static string? KeyName(int vk)
        {
            if (vk >= '0' && vk <= '9') return ((char)vk).ToString();
            if (vk >= 'A' && vk <= 'Z') return ((char)vk).ToString();
            if (vk >= VK_F1 && vk < VK_F1 + 24) return "F" + (vk - VK_F1 + 1);
            switch (vk)
            {
                case VK_PRIOR: return "PageUp";
                case VK_NEXT: return "PageDown";
                case VK_HOME: return "Home";
                case VK_END: return "End";
                default: return null;
            }
        }

        private static HotkeyModifiers ParseModifier(string s)
        {
            switch (s.ToLowerInvariant())
            {
                case "ctrl":
                case "control": return HotkeyModifiers.Ctrl;
                case "alt": return HotkeyModifiers.Alt;
                case "shift": return HotkeyModifiers.Shift;
                case "win":
                case "windows": return HotkeyModifiers.Win;
                default: return HotkeyModifiers.None;
            }
        }

        private static int ParseKey(string s)
        {
            if (s.Length == 1)
            {
                char c = char.ToUpperInvariant(s[0]);
                if ((c >= '0' && c <= '9') || (c >= 'A' && c <= 'Z'))
                    return c;
                return 0;
            }
            var lower = s.ToLowerInvariant();
            switch (lower)
            {
                case "pageup":
                case "pgup": return VK_PRIOR;
                case "pagedown":
                case "pgdn": return VK_NEXT;
                case "home": return VK_HOME;
                case "end": return VK_END;
            }
            if (lower.Length >= 2 && lower[0] == 'f' && int.TryParse(lower.Substring(1), System.Globalization.NumberStyles.None, System.Globalization.CultureInfo.InvariantCulture, out int n)
                && n >= 1 && n <= 24 && lower.Substring(1) == n.ToString(System.Globalization.CultureInfo.InvariantCulture))
                return VK_F1 + n - 1;
            return 0;
        }
    }
}
