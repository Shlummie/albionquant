using System;
using System.Collections.Generic;
using System.Drawing;
using System.Linq;

namespace AlbionMultiboxer
{
    public enum PlaceResult
    {
        Moved,

        /// <summary>The client is a borderless window covering a whole monitor; it was left alone.</summary>
        FullScreen,

        /// <summary>The window is gone or refused the move.</summary>
        Failed,
    }

    /// <summary>
    /// Stage layout placement. Saves each client's WINDOWPLACEMENT once before its first move, places
    /// the client's visible frame on the stage, and puts every saved window back on <see cref="RestoreAll"/>.
    /// </summary>
    public sealed class WindowMover
    {
        private readonly INativeWindows _native;
        private readonly Dictionary<IntPtr, WINDOWPLACEMENT> _saved = new Dictionary<IntPtr, WINDOWPLACEMENT>();
        private readonly object _lock = new object();

        public WindowMover(INativeWindows native)
        {
            _native = native ?? throw new ArgumentNullException(nameof(native));
        }

        public int SavedCount
        {
            get { lock (_lock) return _saved.Count; }
        }

        public bool HasSaved(IntPtr hwnd)
        {
            lock (_lock) return _saved.ContainsKey(hwnd);
        }

        /// <summary>
        /// Moves <paramref name="hwnd"/> so its visible frame (extended frame bounds) matches
        /// <paramref name="stage"/> (screen pixels). With <paramref name="fit"/> the size matches too;
        /// otherwise only the position changes.
        /// </summary>
        public PlaceResult PlaceOnStage(IntPtr hwnd, Rectangle stage, bool fit)
        {
            if (!_native.IsWindow(hwnd) || stage.Width <= 0 || stage.Height <= 0)
                return PlaceResult.Failed;
            if (!_native.TryGetWindowRect(hwnd, out var windowRect))
                return PlaceResult.Failed;
            if (IsFullScreenPopup(_native.GetStyle(hwnd), windowRect, _native.GetMonitorBounds(hwnd)))
                return PlaceResult.FullScreen;

            lock (_lock)
            {
                if (!_saved.ContainsKey(hwnd))
                {
                    if (!_native.TryGetPlacement(hwnd, out var placement))
                        return PlaceResult.Failed;
                    _saved[hwnd] = placement;
                }
            }

            // A client minimised from maximised comes back maximised from the first SW_RESTORE; a second
            // SW_RESTORE takes it to its normal state, so it is never moved while still maximised.
            bool restored = false;
            if (_native.IsMinimized(hwnd))
            {
                _native.Restore(hwnd);
                restored = true;
            }
            if (_native.TryGetPlacement(hwnd, out var current) && current.showCmd == Native.SW_SHOWMAXIMIZED)
            {
                _native.Restore(hwnd);
                restored = true;
            }
            if (restored)
            {
                if (!_native.TryGetWindowRect(hwnd, out windowRect))
                    return PlaceResult.Failed;
                if (IsFullScreenPopup(_native.GetStyle(hwnd), windowRect, _native.GetMonitorBounds(hwnd)))
                {
                    lock (_lock) _saved.Remove(hwnd);
                    return PlaceResult.FullScreen;
                }
            }

            var target = TargetWindowRect(windowRect, _native.TryGetExtendedFrameBounds(hwnd, out var frame) ? frame : windowRect, stage, fit);
            return _native.SetWindowBounds(hwnd, target, fit) ? PlaceResult.Moved : PlaceResult.Failed;
        }

        /// <summary>
        /// One correction pass after <see cref="PlaceOnStage"/>: re-reads the visible frame and, if it is not on the
        /// stage (e.g. the window crossed to a monitor with another DPI, so its invisible borders changed), moves it
        /// once more using the fresh offsets. Never repeats on its own. Returns true when a correction was sent.
        /// </summary>
        public bool CorrectStagePlacement(IntPtr hwnd, Rectangle stage, bool fit)
        {
            if (!HasSaved(hwnd) || !_native.IsWindow(hwnd) || _native.IsMinimized(hwnd) || stage.Width <= 0 || stage.Height <= 0)
                return false;
            if (!_native.TryGetWindowRect(hwnd, out var windowRect))
                return false;
            var frame = _native.TryGetExtendedFrameBounds(hwnd, out var f) ? f : windowRect;
            bool onStage = fit ? frame == stage : frame.Location == stage.Location;
            if (onStage)
                return false;
            var target = TargetWindowRect(windowRect, frame, stage, fit);
            if (target == windowRect)
                return false;
            return _native.SetWindowBounds(hwnd, target, fit);
        }

        /// <summary>Restores every saved window that still exists, then forgets all saved placements.</summary>
        /// <returns>Number of windows restored.</returns>
        public int RestoreAll()
        {
            List<KeyValuePair<IntPtr, WINDOWPLACEMENT>> saved;
            lock (_lock)
            {
                saved = _saved.ToList();
                _saved.Clear();
            }
            int restored = 0;
            foreach (var kv in saved)
            {
                if (!_native.IsWindow(kv.Key))
                    continue;
                var p = kv.Value;
                // Never re-minimise a client the user is playing on, and never activate one: SW_SHOWNORMAL (what
                // GetWindowPlacement reports for a normal window) activates it, so "Restore windows" and exit would
                // pull every client to the front in turn. SW_SHOWNOACTIVATE puts it back at its normal position.
                if (p.showCmd == Native.SW_SHOWMINIMIZED || p.showCmd == Native.SW_SHOWNORMAL)
                    p.showCmd = Native.SW_SHOWNOACTIVATE;
                p.flags |= Native.WPF_ASYNCWINDOWPLACEMENT;
                if (_native.SetPlacement(kv.Key, p))
                    restored++;
            }
            return restored;
        }

        /// <summary>Drops saved placements of windows that no longer exist.</summary>
        public void ForgetClosed()
        {
            lock (_lock)
            {
                foreach (var h in _saved.Keys.Where(h => !_native.IsWindow(h)).ToList())
                    _saved.Remove(h);
            }
        }

        /// <summary>
        /// The window rect that puts the visible frame on <paramref name="stage"/>, accounting for the
        /// invisible borders between <paramref name="windowRect"/> and <paramref name="visibleFrame"/>.
        /// </summary>
        public static Rectangle TargetWindowRect(Rectangle windowRect, Rectangle visibleFrame, Rectangle stage, bool fit)
        {
            int left = visibleFrame.Left - windowRect.Left;
            int top = visibleFrame.Top - windowRect.Top;
            int right = windowRect.Right - visibleFrame.Right;
            int bottom = windowRect.Bottom - visibleFrame.Bottom;
            if (left < 0 || top < 0 || right < 0 || bottom < 0)
                left = top = right = bottom = 0;
            if (!fit)
                return new Rectangle(stage.Left - left, stage.Top - top, windowRect.Width, windowRect.Height);
            return new Rectangle(stage.Left - left, stage.Top - top, stage.Width + left + right, stage.Height + top + bottom);
        }

        /// <summary>A popup (no caption) window that covers its whole monitor: Albion's full-screen modes.</summary>
        public static bool IsFullScreenPopup(long style, Rectangle windowRect, Rectangle monitorBounds)
        {
            bool popup = (style & Native.WS_POPUP) != 0 && (style & Native.WS_CAPTION) != Native.WS_CAPTION;
            return popup && monitorBounds.Width > 0 && windowRect.Contains(monitorBounds);
        }
    }
}
