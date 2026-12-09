using System;
using System.Collections;
using System.Collections.Generic;
using System.Globalization;
using System.IO;
using System.Text;
using System.Web.Script.Serialization;

namespace AlbionMultiboxer
{
    /// <summary>Saved main window position.</summary>
    public sealed class WindowBounds
    {
        public int X { get; set; }
        public int Y { get; set; }
        public int Width { get; set; }
        public int Height { get; set; }
        public bool Maximized { get; set; }
    }

    /// <summary>Multiboxer settings. Plain data; <see cref="SettingsStore"/> reads and writes it.</summary>
    public sealed class MultiboxerSettings
    {
        public const int MinPipWidth = 160;
        public const int MaxPipWidth = 1280;
        public const double MinPipOpacity = 0.4;
        public const double MaxPipOpacity = 1.0;
        public const int MaxLabelLength = 24;

        public LayoutKind Layout { get; set; } = LayoutKind.Grid;

        /// <summary>Slot → label. Missing or empty = no label.</summary>
        public Dictionary<int, string> SlotLabels { get; } = new Dictionary<int, string>();

        /// <summary>Action → hotkey string; an empty string disables that hotkey.</summary>
        public Dictionary<HotkeyAction, string> Hotkeys { get; } = AlbionMultiboxer.Hotkeys.Defaults();

        public bool BmPanelVisible { get; set; } = true;

        /// <summary>Client slot BM rows activate after copying; 0 = the last active client.</summary>
        public int BmTargetSlot { get; set; }

        /// <summary>Stage layout resizes the active client to the stage (false = move only).</summary>
        public bool StageFit { get; set; } = true;

        public PipCorner PipCorner { get; set; } = PipCorner.BottomRight;
        public int PipWidth { get; set; } = 320;
        public double PipOpacity { get; set; } = 0.9;
        public WindowBounds? MainWindow { get; set; }

        public string GetLabel(int slot) => SlotLabels.TryGetValue(slot, out var l) ? l : string.Empty;

        public void SetLabel(int slot, string? label)
        {
            var clean = CleanLabel(label);
            if (clean.Length == 0)
                SlotLabels.Remove(slot);
            else
                SlotLabels[slot] = clean;
        }

        /// <summary>Forces every value into its valid range.</summary>
        public void Clamp()
        {
            PipWidth = Math.Max(MinPipWidth, Math.Min(MaxPipWidth, PipWidth));
            if (double.IsNaN(PipOpacity))
                PipOpacity = 0.9;
            PipOpacity = Math.Max(MinPipOpacity, Math.Min(MaxPipOpacity, PipOpacity));
            if (BmTargetSlot < 0 || BmTargetSlot > ClientTracker.MaxSlots)
                BmTargetSlot = 0;
            if (!Enum.IsDefined(typeof(LayoutKind), Layout))
                Layout = LayoutKind.Grid;
            if (!Enum.IsDefined(typeof(PipCorner), PipCorner))
                PipCorner = PipCorner.BottomRight;
        }

        public MultiboxerSettings Clone() => SettingsStore.Deserialize(SettingsStore.Serialize(this));

        public static string CleanLabel(string? label)
        {
            var s = (label ?? string.Empty).Trim();
            return s.Length > MaxLabelLength ? s.Substring(0, MaxLabelLength).Trim() : s;
        }

        public static string LayoutName(LayoutKind kind)
        {
            switch (kind)
            {
                case LayoutKind.Stage: return "stage";
                case LayoutKind.Pip: return "pip";
                default: return "grid";
            }
        }

        public static LayoutKind? ParseLayout(string? s)
        {
            switch ((s ?? string.Empty).Trim().ToLowerInvariant())
            {
                case "grid": return LayoutKind.Grid;
                case "stage": return LayoutKind.Stage;
                case "pip": return LayoutKind.Pip;
                default: return null;
            }
        }

        public static string CornerName(PipCorner corner)
        {
            switch (corner)
            {
                case PipCorner.BottomLeft: return "bottom-left";
                case PipCorner.TopRight: return "top-right";
                case PipCorner.TopLeft: return "top-left";
                default: return "bottom-right";
            }
        }

        public static PipCorner? ParseCorner(string? s)
        {
            switch ((s ?? string.Empty).Trim().ToLowerInvariant())
            {
                case "bottom-right": return PipCorner.BottomRight;
                case "bottom-left": return PipCorner.BottomLeft;
                case "top-right": return PipCorner.TopRight;
                case "top-left": return PipCorner.TopLeft;
                default: return null;
            }
        }
    }

    /// <summary>Finds the Siphoned installation the multiboxer belongs to.</summary>
    public static class SiphonedPaths
    {
        /// <summary>
        /// Walks up from <paramref name="startDirectory"/> (inclusive) to the first folder that contains
        /// <c>Siphoned.bat</c> or a <c>siphoned</c> folder. Null when none.
        /// </summary>
        public static string? FindRoot(string? startDirectory)
        {
            if (string.IsNullOrEmpty(startDirectory))
                return null;
            DirectoryInfo? dir;
            try
            {
                dir = new DirectoryInfo(startDirectory);
            }
            catch (ArgumentException)
            {
                return null;
            }
            while (dir != null)
            {
                try
                {
                    if (File.Exists(Path.Combine(dir.FullName, "Siphoned.bat")) || Directory.Exists(Path.Combine(dir.FullName, "siphoned")))
                        return dir.FullName;
                }
                catch (IOException)
                {
                }
                catch (UnauthorizedAccessException)
                {
                }
                dir = dir.Parent;
            }
            return null;
        }

        public static string DataDirectory(string root) => Path.Combine(root, "data");
    }

    /// <summary>Loads and atomically saves <see cref="MultiboxerSettings"/> as JSON.</summary>
    public sealed class SettingsStore
    {
        public const string FileName = "multiboxer.json";

        public SettingsStore(string path)
        {
            FilePath = path;
        }

        public string FilePath { get; }

        /// <summary>Set by <see cref="Load"/> when the file could not be used (e.g. renamed to .bad).</summary>
        public string? LoadProblem { get; private set; }

        /// <summary><c>&lt;root&gt;/data/multiboxer.json</c> inside Siphoned, else <c>%APPDATA%/Siphoned/multiboxer.json</c>.</summary>
        public static string ResolvePath(string? siphonedRoot, string appDataDirectory)
        {
            if (!string.IsNullOrEmpty(siphonedRoot))
                return Path.Combine(SiphonedPaths.DataDirectory(siphonedRoot!), FileName);
            return Path.Combine(appDataDirectory, "Siphoned", FileName);
        }

        public static SettingsStore ForApplication(string exeDirectory)
        {
            var root = SiphonedPaths.FindRoot(exeDirectory);
            var appData = Environment.GetFolderPath(Environment.SpecialFolder.ApplicationData);
            return new SettingsStore(ResolvePath(root, appData));
        }

        public MultiboxerSettings Load()
        {
            LoadProblem = null;
            string text;
            try
            {
                if (!File.Exists(FilePath))
                    return new MultiboxerSettings();
                text = File.ReadAllText(FilePath, Encoding.UTF8);
            }
            catch (Exception ex) when (ex is IOException || ex is UnauthorizedAccessException)
            {
                LoadProblem = "Could not read " + FilePath + ": " + ex.Message;
                return new MultiboxerSettings();
            }

            try
            {
                return Deserialize(text);
            }
            catch (Exception ex) when (ex is ArgumentException || ex is InvalidOperationException || ex is FormatException)
            {
                var bad = FilePath + ".bad";
                try
                {
                    if (File.Exists(bad))
                        File.Delete(bad);
                    File.Move(FilePath, bad);
                    LoadProblem = "Settings file was unreadable; saved it as " + Path.GetFileName(bad) + " and used defaults.";
                }
                catch (Exception moveEx) when (moveEx is IOException || moveEx is UnauthorizedAccessException)
                {
                    LoadProblem = "Settings file was unreadable; using defaults.";
                }
                return new MultiboxerSettings();
            }
        }

        /// <summary>Writes a temp file beside the target, then replaces the target.</summary>
        public void Save(MultiboxerSettings settings)
        {
            var dir = Path.GetDirectoryName(FilePath);
            if (!string.IsNullOrEmpty(dir))
                Directory.CreateDirectory(dir);
            var tmp = FilePath + ".tmp";
            File.WriteAllText(tmp, Serialize(settings), new UTF8Encoding(false));
            if (File.Exists(FilePath))
            {
                try
                {
                    File.Replace(tmp, FilePath, null, true);
                }
                catch (IOException)
                {
                    // Some synced folders refuse ReplaceFile; fall back to copy-over.
                    File.Copy(tmp, FilePath, true);
                    File.Delete(tmp);
                }
            }
            else
            {
                File.Move(tmp, FilePath);
            }
        }

        public static string Serialize(MultiboxerSettings s)
        {
            var labels = new SortedDictionary<string, object>(StringComparer.Ordinal);
            foreach (var kv in s.SlotLabels)
                labels[kv.Key.ToString(CultureInfo.InvariantCulture)] = kv.Value;
            var hotkeys = new Dictionary<string, object>();
            foreach (var a in Hotkeys.AllActions)
                hotkeys[Hotkeys.SettingName(a)] = s.Hotkeys.TryGetValue(a, out var h) ? h : Hotkeys.DefaultString(a);

            var root = new Dictionary<string, object?>
            {
                ["layout"] = MultiboxerSettings.LayoutName(s.Layout),
                ["slotLabels"] = labels,
                ["hotkeys"] = hotkeys,
                ["bmPanelVisible"] = s.BmPanelVisible,
                ["bmTargetSlot"] = s.BmTargetSlot,
                ["stageFit"] = s.StageFit,
                ["pipCorner"] = MultiboxerSettings.CornerName(s.PipCorner),
                ["pipWidth"] = s.PipWidth,
                ["pipOpacity"] = s.PipOpacity,
            };
            if (s.MainWindow != null)
            {
                root["mainWindow"] = new Dictionary<string, object>
                {
                    ["x"] = s.MainWindow.X,
                    ["y"] = s.MainWindow.Y,
                    ["width"] = s.MainWindow.Width,
                    ["height"] = s.MainWindow.Height,
                    ["maximized"] = s.MainWindow.Maximized,
                };
            }
            return new JavaScriptSerializer().Serialize(root);
        }

        /// <summary>Parses settings JSON. Missing fields keep defaults, unknown fields are ignored,
        /// out-of-range values are clamped. Throws when the text is not a JSON object.</summary>
        public static MultiboxerSettings Deserialize(string json)
        {
            var parsed = new JavaScriptSerializer().DeserializeObject(json);
            if (!(parsed is IDictionary<string, object> root))
                throw new FormatException("Settings JSON is not an object.");

            var s = new MultiboxerSettings();
            if (root.TryGetValue("layout", out var layout) && MultiboxerSettings.ParseLayout(layout as string) is LayoutKind lk)
                s.Layout = lk;

            if (root.TryGetValue("slotLabels", out var labelsObj) && labelsObj is IDictionary<string, object> labels)
            {
                foreach (var kv in labels)
                {
                    if (int.TryParse(kv.Key, NumberStyles.None, CultureInfo.InvariantCulture, out int slot)
                        && slot >= 1 && slot <= ClientTracker.MaxSlots && kv.Value is string label)
                        s.SetLabel(slot, label);
                }
            }

            if (root.TryGetValue("hotkeys", out var hkObj) && hkObj is IDictionary<string, object> hk)
            {
                foreach (var a in Hotkeys.AllActions)
                {
                    if (!hk.TryGetValue(Hotkeys.SettingName(a), out var v) || !(v is string str))
                        continue;
                    if (str.Trim().Length == 0)
                        s.Hotkeys[a] = string.Empty;
                    else if (Hotkeys.Normalize(str) is string norm)
                        s.Hotkeys[a] = norm;
                }
            }

            if (TryBool(root, "bmPanelVisible", out bool bmv)) s.BmPanelVisible = bmv;
            if (TryNumber(root, "bmTargetSlot", out double slotNum)) s.BmTargetSlot = (int)slotNum;
            if (TryBool(root, "stageFit", out bool fit)) s.StageFit = fit;
            if (root.TryGetValue("pipCorner", out var corner) && MultiboxerSettings.ParseCorner(corner as string) is PipCorner pc)
                s.PipCorner = pc;
            if (TryNumber(root, "pipWidth", out double pw)) s.PipWidth = (int)Math.Round(Math.Max(int.MinValue, Math.Min(int.MaxValue, pw)));
            if (TryNumber(root, "pipOpacity", out double po)) s.PipOpacity = po;

            if (root.TryGetValue("mainWindow", out var mwObj) && mwObj is IDictionary<string, object> mw
                && TryNumber(mw, "x", out double x) && TryNumber(mw, "y", out double y)
                && TryNumber(mw, "width", out double w) && TryNumber(mw, "height", out double h)
                && w > 0 && h > 0 && w < 100000 && h < 100000 && Math.Abs(x) < 100000 && Math.Abs(y) < 100000)
            {
                s.MainWindow = new WindowBounds
                {
                    X = (int)x,
                    Y = (int)y,
                    Width = (int)w,
                    Height = (int)h,
                    Maximized = TryBool(mw, "maximized", out bool max) && max,
                };
            }

            s.Clamp();
            return s;
        }

        private static bool TryBool(IDictionary<string, object> d, string key, out bool value)
        {
            if (d.TryGetValue(key, out var o) && o is bool b)
            {
                value = b;
                return true;
            }
            value = false;
            return false;
        }

        private static bool TryNumber(IDictionary<string, object> d, string key, out double value)
        {
            value = 0;
            if (!d.TryGetValue(key, out var o) || o == null || o is bool || o is string || o is IEnumerable)
                return false;
            if (o is IConvertible c)
            {
                try
                {
                    value = c.ToDouble(CultureInfo.InvariantCulture);
                    return !double.IsNaN(value) && !double.IsInfinity(value);
                }
                catch (Exception ex) when (ex is FormatException || ex is InvalidCastException || ex is OverflowException)
                {
                    return false;
                }
            }
            return false;
        }
    }
}
