using System.IO;
using AlbionMultiboxer;

namespace Multiboxer.Tests
{
    public static class SettingsTests
    {
        public static void DefaultsMatchSpec()
        {
            var s = new MultiboxerSettings();
            Assert.Equal(LayoutKind.Grid, s.Layout, "layout grid");
            Assert.True(s.BmPanelVisible, "BM panel visible");
            Assert.Equal(0, s.BmTargetSlot, "target = last active client");
            Assert.True(s.StageFit, "stage fit on");
            Assert.Equal(PipCorner.BottomRight, s.PipCorner, "PiP bottom-right");
            Assert.Equal(320, s.PipWidth, "PiP width 320");
            Assert.Near(0.9, s.PipOpacity, 1e-9, "PiP opacity 0.9");
            Assert.Equal("Ctrl+Alt+1", s.Hotkeys[HotkeyAction.Slot1], "default hotkeys present");
            Assert.True(s.MainWindow == null, "no saved bounds");
        }

        public static void RoundTripThroughFile()
        {
            using (var tmp = new TempDir())
            {
                var path = tmp.Combine("data", SettingsStore.FileName);
                var store = new SettingsStore(path);
                var s = new MultiboxerSettings
                {
                    Layout = LayoutKind.Stage,
                    BmPanelVisible = false,
                    BmTargetSlot = 3,
                    StageFit = false,
                    PipCorner = PipCorner.TopLeft,
                    PipWidth = 400,
                    PipOpacity = 0.55,
                    MainWindow = new WindowBounds { X = -1500, Y = 40, Width = 1400, Height = 900, Maximized = true },
                };
                s.SetLabel(1, "Main");
                s.SetLabel(2, "  Gatherer \"Bob\" ");
                s.Hotkeys[HotkeyAction.Slot1] = "Shift+F9";
                s.Hotkeys[HotkeyAction.NextClient] = string.Empty;
                store.Save(s);
                Assert.True(File.Exists(path), "file written (directory created)");
                Assert.False(File.Exists(path + ".tmp"), "temp file replaced");

                var back = store.Load();
                Assert.True(store.LoadProblem == null, "no load problem");
                Assert.Equal(LayoutKind.Stage, back.Layout, "layout");
                Assert.False(back.BmPanelVisible, "bm panel");
                Assert.Equal(3, back.BmTargetSlot, "target slot");
                Assert.False(back.StageFit, "stage fit");
                Assert.Equal(PipCorner.TopLeft, back.PipCorner, "corner");
                Assert.Equal(400, back.PipWidth, "width");
                Assert.Near(0.55, back.PipOpacity, 1e-9, "opacity");
                Assert.Equal("Main", back.GetLabel(1), "label 1");
                Assert.Equal("Gatherer \"Bob\"", back.GetLabel(2), "label 2 trimmed and escaped");
                Assert.Equal(string.Empty, back.GetLabel(3), "no label 3");
                Assert.Equal("Shift+F9", back.Hotkeys[HotkeyAction.Slot1], "custom hotkey");
                Assert.Equal(string.Empty, back.Hotkeys[HotkeyAction.NextClient], "disabled hotkey stays disabled");
                Assert.Equal("Ctrl+Alt+2", back.Hotkeys[HotkeyAction.Slot2], "untouched hotkey");
                Assert.True(back.MainWindow != null, "bounds saved");
                Assert.Equal(-1500, back.MainWindow!.X, "x");
                Assert.Equal(1400, back.MainWindow.Width, "width");
                Assert.True(back.MainWindow.Maximized, "maximized");

                // Overwrite an existing file (replace path).
                back.PipWidth = 500;
                store.Save(back);
                Assert.Equal(500, store.Load().PipWidth, "second save replaced the file");
                Assert.False(File.Exists(path + ".tmp"), "no temp file left after replace");
            }
        }

        public static void MissingFileGivesDefaults()
        {
            using (var tmp = new TempDir())
            {
                var store = new SettingsStore(tmp.Combine("nope", SettingsStore.FileName));
                var s = store.Load();
                Assert.Equal(LayoutKind.Grid, s.Layout, "defaults");
                Assert.True(store.LoadProblem == null, "missing file is not a problem");
            }
        }

        public static void CorruptFileRenamedToBadAndDefaultsUsed()
        {
            foreach (var junk in new[] { "{not json", "[1,2,3]", "\"text\"", "" })
            {
                using (var tmp = new TempDir())
                {
                    var path = tmp.Combine(SettingsStore.FileName);
                    File.WriteAllText(path, junk);
                    File.WriteAllText(path + ".bad", "older bad file");
                    var store = new SettingsStore(path);
                    var s = store.Load();
                    Assert.Equal(LayoutKind.Grid, s.Layout, "defaults for " + junk);
                    Assert.Equal(320, s.PipWidth, "default width for " + junk);
                    Assert.False(File.Exists(path), "corrupt file moved away: " + junk);
                    Assert.True(File.Exists(path + ".bad"), ".bad file exists: " + junk);
                    Assert.Equal(junk, File.ReadAllText(path + ".bad"), ".bad holds the corrupt content: " + junk);
                    Assert.True(store.LoadProblem != null, "problem reported: " + junk);
                }
            }
        }

        public static void UnknownFieldsIgnoredMissingFieldsDefault()
        {
            var s = SettingsStore.Deserialize("{\"layout\":\"pip\",\"future\":{\"a\":[1,2]},\"hotkeys\":{\"slot1\":\"shift+f9\",\"bogus\":\"Ctrl+Alt+Q\"},\"slotLabels\":{\"2\":\"Alt\",\"12\":\"x\",\"abc\":\"y\"}}");
            Assert.Equal(LayoutKind.Pip, s.Layout, "known field read");
            Assert.Equal("Shift+F9", s.Hotkeys[HotkeyAction.Slot1], "hotkey normalised");
            Assert.Equal("Ctrl+Alt+2", s.Hotkeys[HotkeyAction.Slot2], "missing hotkey default");
            Assert.Equal("Alt", s.GetLabel(2), "label read");
            Assert.Equal(1, s.SlotLabels.Count, "out-of-range slot labels ignored");
            Assert.True(s.BmPanelVisible, "missing bool default");
            Assert.Equal(320, s.PipWidth, "missing number default");
        }

        public static void ValuesAreClamped()
        {
            var s = SettingsStore.Deserialize("{\"pipOpacity\":5,\"pipWidth\":10,\"bmTargetSlot\":12,\"layout\":\"weird\",\"pipCorner\":\"middle\",\"hotkeys\":{\"slot3\":\"banana\",\"show\":\"\"},\"stageFit\":\"yes\"}");
            Assert.Near(1.0, s.PipOpacity, 1e-9, "opacity clamped to 1");
            Assert.Equal(MultiboxerSettings.MinPipWidth, s.PipWidth, "width clamped up");
            Assert.Equal(0, s.BmTargetSlot, "invalid target slot -> last active");
            Assert.Equal(LayoutKind.Grid, s.Layout, "unknown layout -> grid");
            Assert.Equal(PipCorner.BottomRight, s.PipCorner, "unknown corner -> bottom-right");
            Assert.Equal("Ctrl+Alt+3", s.Hotkeys[HotkeyAction.Slot3], "invalid hotkey -> default");
            Assert.Equal(string.Empty, s.Hotkeys[HotkeyAction.ShowMultiboxer], "empty hotkey -> disabled");
            Assert.True(s.StageFit, "wrong type -> default");

            var low = SettingsStore.Deserialize("{\"pipOpacity\":0.1,\"pipWidth\":99999,\"bmTargetSlot\":-3}");
            Assert.Near(0.4, low.PipOpacity, 1e-9, "opacity clamped to 0.4");
            Assert.Equal(MultiboxerSettings.MaxPipWidth, low.PipWidth, "width clamped down");
            Assert.Equal(0, low.BmTargetSlot, "negative target slot -> 0");

            var label = new MultiboxerSettings();
            label.SetLabel(1, new string('x', 100));
            Assert.Equal(MultiboxerSettings.MaxLabelLength, label.GetLabel(1).Length, "label length capped");
            label.SetLabel(1, "   ");
            Assert.Equal(string.Empty, label.GetLabel(1), "blank label removes it");
        }

        public static void PathPrefersSiphonedRootElseAppData()
        {
            using (var tmp = new TempDir())
            {
                var root = tmp.Combine("Siphoned");
                var exeDir = Path.Combine(root, "multiboxer", "bin", "Release", "net48");
                Directory.CreateDirectory(exeDir);
                File.WriteAllText(Path.Combine(root, "Siphoned.bat"), "@echo off");
                Assert.Equal(root, SiphonedPaths.FindRoot(exeDir), "walks up to the folder with Siphoned.bat");
                Assert.Equal(root, SiphonedPaths.FindRoot(root), "the exe folder itself can be the root (release zip)");

                var appData = tmp.Combine("AppData");
                Assert.Equal(Path.Combine(root, "data", "multiboxer.json"), SettingsStore.ResolvePath(SiphonedPaths.FindRoot(exeDir), appData), "root/data path");

                using (var elsewhere = new TempDir())
                {
                    var other = elsewhere.Combine("Elsewhere", "bin");
                    Directory.CreateDirectory(other);
                    var found = SiphonedPaths.FindRoot(other);
                    Assert.True(found == null || !found.StartsWith(elsewhere.Path, System.StringComparison.OrdinalIgnoreCase), "no root inside a tree without markers");
                }
                Assert.Equal(Path.Combine(appData, "Siphoned", "multiboxer.json"), SettingsStore.ResolvePath(null, appData), "APPDATA fallback");

                var pkgRoot = tmp.Combine("Dev");
                Directory.CreateDirectory(Path.Combine(pkgRoot, "siphoned"));
                var devExe = Path.Combine(pkgRoot, "multiboxer", "bin");
                Directory.CreateDirectory(devExe);
                Assert.Equal(pkgRoot, SiphonedPaths.FindRoot(devExe), "a siphoned/ folder also marks the root");
            }
        }
    }
}
