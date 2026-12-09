using System.Drawing;
using System.Linq;
using AlbionMultiboxer;

namespace Multiboxer.Tests
{
    public static class WindowMoverTests
    {
        private static readonly Rectangle Stage = new Rectangle(50, 60, 800, 450);

        public static void VisibleFrameOffsetAppliedWhenFitting()
        {
            var fake = new FakeWindows();
            var w = fake.Add(1); // window 100,100 1000x700; invisible borders 7/0/7/7
            var mover = new WindowMover(fake);
            Assert.Equal(PlaceResult.Moved, mover.PlaceOnStage(w.Handle, Stage, true), "moved");
            var move = fake.Moves.Single();
            Assert.True(move.Resize, "fit resizes");
            Assert.Equal(new Rectangle(43, 60, 814, 457), move.Bounds, "window rect includes the invisible borders");
            Assert.Equal(Stage, w.Frame, "visible frame lands exactly on the stage");
            Assert.Equal(0, fake.Activations.Count, "placing never activates");
        }

        public static void MoveOnlyKeepsSize()
        {
            var fake = new FakeWindows();
            var w = fake.Add(1);
            var mover = new WindowMover(fake);
            mover.PlaceOnStage(w.Handle, Stage, false);
            var move = fake.Moves.Single();
            Assert.False(move.Resize, "position only");
            Assert.Equal(new Point(43, 60), move.Bounds.Location, "visible frame's top-left on the stage's top-left");
            Assert.Equal(new Size(1000, 700), w.WindowRect.Size, "size unchanged");
            Assert.Equal(Stage.Location, w.Frame.Location, "visible frame at the stage corner");
        }

        public static void PlacementSavedOnceBeforeFirstMove()
        {
            var fake = new FakeWindows();
            var w = fake.Add(1);
            var original = w.Placement;
            var mover = new WindowMover(fake);
            mover.PlaceOnStage(w.Handle, Stage, true);
            mover.PlaceOnStage(w.Handle, new Rectangle(0, 0, 640, 360), true);
            mover.PlaceOnStage(w.Handle, new Rectangle(10, 10, 300, 200), false);
            Assert.Equal(3, fake.Moves.Count, "three moves");
            Assert.Equal(1, mover.SavedCount, "one saved placement");

            Assert.Equal(1, mover.RestoreAll(), "one window restored");
            var set = fake.PlacementsSet.Single();
            Assert.Equal(original.rcNormalPosition.ToRectangle(), set.Placement.rcNormalPosition.ToRectangle(), "restored to the placement before the first move");
            Assert.Equal(new Rectangle(100, 100, 1000, 700), w.WindowRect, "window back where it was");
            Assert.True((set.Placement.flags & Native.WPF_ASYNCWINDOWPLACEMENT) != 0, "restore never blocks on the game's thread");
        }

        public static void RestoreOnlyExistingWindowsAndForgetAll()
        {
            var fake = new FakeWindows();
            var a = fake.Add(1);
            var b = fake.Add(2);
            var mover = new WindowMover(fake);
            mover.PlaceOnStage(a.Handle, Stage, true);
            mover.PlaceOnStage(b.Handle, Stage, true);
            Assert.Equal(2, mover.SavedCount, "both saved");

            fake.Close(b);
            Assert.Equal(1, mover.RestoreAll(), "only the existing window restored");
            Assert.True(fake.PlacementsSet.All(p => p.Handle == a.Handle), "closed window untouched");
            Assert.Equal(0, mover.SavedCount, "restore forgets every saved placement");
            Assert.False(mover.HasSaved(a.Handle), "forgotten");
            Assert.Equal(0, mover.RestoreAll(), "second restore does nothing");
            Assert.Equal(1, fake.PlacementsSet.Count, "no extra SetWindowPlacement");

            // After a restore the next move saves afresh.
            mover.PlaceOnStage(a.Handle, new Rectangle(0, 0, 400, 300), true);
            Assert.True(mover.HasSaved(a.Handle), "saved again on the next move");
        }

        public static void MinimizedOrMaximizedClientRestoredBeforeMoveAndNeverReminimized()
        {
            var fake = new FakeWindows();
            var w = fake.Add(1, x =>
            {
                x.Minimized = true;
                x.Placement.showCmd = Native.SW_SHOWMINIMIZED;
                x.WindowRect = new Rectangle(-32000, -32000, 160, 28);
            });
            var mover = new WindowMover(fake);
            Assert.Equal(PlaceResult.Moved, mover.PlaceOnStage(w.Handle, Stage, true), "moved");
            Assert.Equal(1, fake.Restores.Count, "restored before moving");
            Assert.Equal(Stage, w.Frame, "placed after restoring");

            mover.RestoreAll();
            var set = fake.PlacementsSet.Single();
            Assert.Equal(Native.SW_SHOWNOACTIVATE, set.Placement.showCmd, "restore shows it normally instead of minimising it again");

            var max = fake.Add(2, x => x.Placement.showCmd = Native.SW_SHOWMAXIMIZED);
            mover.PlaceOnStage(max.Handle, Stage, true);
            Assert.Equal(2, fake.Restores.Count, "maximised window un-maximised before the move");
        }

        public static void MinimizedFromMaximizedRestoredTwiceThenMovedNormal()
        {
            var fake = new FakeWindows();
            var w = fake.Add(1, x =>
            {
                x.Minimized = true;
                x.Placement.showCmd = Native.SW_SHOWMINIMIZED;
                x.Placement.flags = Native.WPF_RESTORETOMAXIMIZED;
                x.WindowRect = new Rectangle(-32000, -32000, 160, 28);
            });
            var mover = new WindowMover(fake);
            Assert.Equal(PlaceResult.Moved, mover.PlaceOnStage(w.Handle, Stage, true), "moved");
            Assert.Equal(2, fake.Restores.Count, "first restore brings it back maximised, second makes it normal");
            Assert.Equal(0, fake.MovesWhileMaximized, "never moved while maximised");
            Assert.Equal(Native.SW_SHOWNORMAL, w.Placement.showCmd, "normal state when placed");
            Assert.Equal(Stage, w.Frame, "visible frame on the stage using the normal-state borders");
        }

        public static void FullScreenCheckRepeatedAfterRestore()
        {
            var fake = new FakeWindows();
            var w = fake.Add(1, x =>
            {
                x.Style = FakeWindow.Popup;
                x.Borders = new Padding(0, 0, 0, 0);
                x.Minimized = true;
                x.Placement.showCmd = Native.SW_SHOWMINIMIZED;
                x.Placement.rcNormalPosition = new Native.RECT(fake.Monitor);
                x.WindowRect = new Rectangle(-32000, -32000, 160, 28);
            });
            var mover = new WindowMover(fake);
            Assert.Equal(PlaceResult.FullScreen, mover.PlaceOnStage(w.Handle, Stage, true), "full screen once restored");
            Assert.Equal(0, fake.Moves.Count, "not moved");
            Assert.Equal(0, mover.SavedCount, "saved placement dropped");
        }

        public static void OneCorrectionPassAfterBordersChange()
        {
            var fake = new FakeWindows();
            var w = fake.Add(1);
            var mover = new WindowMover(fake);
            Assert.False(mover.CorrectStagePlacement(w.Handle, Stage, true), "never corrects a window it did not place");

            mover.PlaceOnStage(w.Handle, Stage, true);
            Assert.False(mover.CorrectStagePlacement(w.Handle, Stage, true), "no correction when the frame is on the stage");
            Assert.Equal(1, fake.Moves.Count, "no extra move");

            // The window landed on a monitor with another DPI: its invisible borders grew.
            w.Borders = new Padding(10, 0, 10, 10);
            Assert.True(Stage != w.Frame, "frame is off the stage after the DPI change");
            Assert.True(mover.CorrectStagePlacement(w.Handle, Stage, true), "correction sent");
            Assert.Equal(2, fake.Moves.Count, "exactly one extra move");
            Assert.Equal(Stage, w.Frame, "frame on the stage with the fresh offsets");
            Assert.False(mover.CorrectStagePlacement(w.Handle, Stage, true), "nothing left to correct");

            // Move-only mode corrects position, never size.
            w.Borders = new Padding(4, 0, 4, 4);
            Assert.True(mover.CorrectStagePlacement(w.Handle, Stage, false), "position corrected");
            Assert.False(fake.Moves.Last().Resize, "move-only correction keeps the size");
            Assert.Equal(Stage.Location, w.Frame.Location, "frame corner on the stage corner");
        }

        public static void FullScreenPopupLeftAlone()
        {
            var fake = new FakeWindows();
            var w = fake.Add(1, x =>
            {
                x.Style = FakeWindow.Popup;
                x.WindowRect = fake.Monitor;
                x.Borders = new Padding(0, 0, 0, 0);
            });
            var mover = new WindowMover(fake);
            Assert.Equal(PlaceResult.FullScreen, mover.PlaceOnStage(w.Handle, Stage, true), "full-screen detected");
            Assert.Equal(0, fake.Moves.Count, "not moved");
            Assert.Equal(0, mover.SavedCount, "nothing saved");

            Assert.False(WindowMover.IsFullScreenPopup(FakeWindow.OverlappedWindow, fake.Monitor, fake.Monitor), "maximised captioned window is not a popup");
            Assert.False(WindowMover.IsFullScreenPopup(FakeWindow.Popup, new Rectangle(0, 0, 1280, 720), fake.Monitor), "small popup is not full screen");
        }

        public static void GoneWindowFailsWithoutSaving()
        {
            var fake = new FakeWindows();
            var w = fake.Add(1);
            fake.Close(w);
            var mover = new WindowMover(fake);
            Assert.Equal(PlaceResult.Failed, mover.PlaceOnStage(w.Handle, Stage, true), "closed window");
            Assert.Equal(0, mover.SavedCount, "nothing saved");
        }

        public static void RestoreNeverActivatesANormalClient()
        {
            var fake = new FakeWindows();
            var normal = fake.Add(1); // GetWindowPlacement reports SW_SHOWNORMAL, which would activate on restore
            var max = fake.Add(2, x => x.Placement.showCmd = Native.SW_SHOWMAXIMIZED);
            var mover = new WindowMover(fake);
            mover.PlaceOnStage(normal.Handle, Stage, true);
            mover.PlaceOnStage(max.Handle, Stage, true);

            Assert.Equal(2, mover.RestoreAll(), "both restored");
            Assert.Equal(Native.SW_SHOWNOACTIVATE, fake.PlacementsSet.Single(p => p.Handle == normal.Handle).Placement.showCmd,
                "a normal client goes back to its position without being activated");
            Assert.Equal(new Rectangle(100, 100, 1000, 700), normal.WindowRect, "back where it was");
            Assert.Equal(Native.SW_SHOWMAXIMIZED, fake.PlacementsSet.Single(p => p.Handle == max.Handle).Placement.showCmd,
                "a maximised client goes back maximised");
            Assert.Equal(0, fake.Activations.Count, "nothing activated");
        }
    }
}
