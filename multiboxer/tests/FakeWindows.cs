using System;
using System.Collections.Generic;
using System.Drawing;
using System.Linq;
using AlbionMultiboxer;

namespace Multiboxer.Tests
{
    internal sealed class FakeWindow
    {
        public const long OverlappedWindow = 0x00CF0000L; // WS_OVERLAPPEDWINDOW
        public const long Popup = 0x80000000L;

        public IntPtr Handle;
        public int Pid;
        public string Class = ClientTracker.ClientWindowClass;
        public string Title = "Albion Online Client";
        public bool Visible = true;
        public bool Minimized;
        public bool Exists = true;
        public IntPtr Owner = IntPtr.Zero;
        public long Style = OverlappedWindow;
        public Rectangle WindowRect = new Rectangle(100, 100, 1000, 700);

        /// <summary>Invisible resize borders: left, top, right, bottom.</summary>
        public Padding Borders = new Padding(7, 0, 7, 7);

        public Size ClientSize = new Size(1280, 720);
        public WINDOWPLACEMENT Placement = WINDOWPLACEMENT.Create();

        public Rectangle Frame => Rectangle.FromLTRB(WindowRect.Left + Borders.Left, WindowRect.Top + Borders.Top,
            WindowRect.Right - Borders.Right, WindowRect.Bottom - Borders.Bottom);
    }

    internal struct Padding
    {
        public Padding(int left, int top, int right, int bottom)
        {
            Left = left;
            Top = top;
            Right = right;
            Bottom = bottom;
        }

        public int Left, Top, Right, Bottom;
    }

    /// <summary>In-memory window system. Records every mutating call; touches no real window.</summary>
    internal sealed class FakeWindows : INativeWindows
    {
        private long _nextHandle = 0x1000;

        public readonly List<FakeWindow> Windows = new List<FakeWindow>();
        public readonly List<int> AlbionPids = new List<int>();
        public Rectangle Monitor = new Rectangle(0, 0, 1920, 1080);
        public IntPtr Foreground;

        public readonly List<(IntPtr Handle, Rectangle Bounds, bool Resize)> Moves = new List<(IntPtr, Rectangle, bool)>();
        public readonly List<(IntPtr Handle, WINDOWPLACEMENT Placement)> PlacementsSet = new List<(IntPtr, WINDOWPLACEMENT)>();
        public readonly List<IntPtr> Restores = new List<IntPtr>();
        public readonly List<IntPtr> AsyncRestores = new List<IntPtr>();
        public int MovesWhileMaximized;
        public readonly List<IntPtr> Activations = new List<IntPtr>();

        public int CurrentProcessId { get; set; } = 4242;

        public FakeWindow Add(int pid, Action<FakeWindow>? configure = null)
        {
            var w = new FakeWindow { Handle = new IntPtr(_nextHandle++), Pid = pid };
            w.Placement.showCmd = Native.SW_SHOWNORMAL;
            w.Placement.rcNormalPosition = new Native.RECT(w.WindowRect);
            configure?.Invoke(w);
            Windows.Add(w);
            return w;
        }

        public void Close(FakeWindow w)
        {
            w.Exists = false;
            Windows.Remove(w);
        }

        private FakeWindow? Find(IntPtr h) => Windows.FirstOrDefault(w => w.Handle == h && w.Exists);

        public IReadOnlyList<int> GetAlbionProcessIds() => AlbionPids.ToList();

        public IReadOnlyList<IntPtr> EnumTopLevelWindows() => Windows.Where(w => w.Exists).Select(w => w.Handle).ToList();

        public string GetClassName(IntPtr hwnd) => Find(hwnd)?.Class ?? string.Empty;

        public string GetWindowText(IntPtr hwnd) => Find(hwnd)?.Title ?? string.Empty;

        public int GetWindowProcessId(IntPtr hwnd) => Find(hwnd)?.Pid ?? 0;

        public bool IsWindow(IntPtr hwnd) => Find(hwnd) != null;

        public bool IsVisible(IntPtr hwnd) => Find(hwnd)?.Visible ?? false;

        public bool IsMinimized(IntPtr hwnd) => Find(hwnd)?.Minimized ?? false;

        public IntPtr GetOwner(IntPtr hwnd) => Find(hwnd)?.Owner ?? IntPtr.Zero;

        public long GetStyle(IntPtr hwnd) => Find(hwnd)?.Style ?? 0;

        public bool TryGetWindowRect(IntPtr hwnd, out Rectangle rect)
        {
            var w = Find(hwnd);
            rect = w?.WindowRect ?? Rectangle.Empty;
            return w != null;
        }

        public bool TryGetExtendedFrameBounds(IntPtr hwnd, out Rectangle rect)
        {
            var w = Find(hwnd);
            rect = w?.Frame ?? Rectangle.Empty;
            return w != null;
        }

        public bool TryGetClientSize(IntPtr hwnd, out Size size)
        {
            var w = Find(hwnd);
            size = w?.ClientSize ?? Size.Empty;
            return w != null && !w.Minimized;
        }

        public Rectangle GetMonitorBounds(IntPtr hwnd) => Monitor;

        public bool TryGetPlacement(IntPtr hwnd, out WINDOWPLACEMENT placement)
        {
            var w = Find(hwnd);
            placement = w?.Placement ?? WINDOWPLACEMENT.Create();
            return w != null;
        }

        public bool SetPlacement(IntPtr hwnd, WINDOWPLACEMENT placement)
        {
            var w = Find(hwnd);
            if (w == null)
                return false;
            PlacementsSet.Add((hwnd, placement));
            w.Placement = placement;
            w.WindowRect = placement.rcNormalPosition.ToRectangle();
            w.Minimized = placement.showCmd == Native.SW_SHOWMINIMIZED;
            return true;
        }

        public bool SetWindowBounds(IntPtr hwnd, Rectangle bounds, bool resize)
        {
            var w = Find(hwnd);
            if (w == null)
                return false;
            Moves.Add((hwnd, bounds, resize));
            if (w.Placement.showCmd == Native.SW_SHOWMAXIMIZED)
                MovesWhileMaximized++;
            w.WindowRect = resize ? bounds : new Rectangle(bounds.Location, w.WindowRect.Size);
            w.Placement.rcNormalPosition = new Native.RECT(w.WindowRect);
            return true;
        }

        /// <summary>
        /// Win32 SW_RESTORE: a minimised window with WPF_RESTORETOMAXIMIZED comes back maximised; a maximised
        /// window goes back to its normal position; any other minimised window goes back to normal.
        /// </summary>
        public void Restore(IntPtr hwnd)
        {
            var w = Find(hwnd);
            if (w == null)
                return;
            Restores.Add(hwnd);
            ApplyRestore(w);
        }

        public void RestoreAsync(IntPtr hwnd)
        {
            var w = Find(hwnd);
            if (w == null)
                return;
            AsyncRestores.Add(hwnd);
            ApplyRestore(w);
        }

        private void ApplyRestore(FakeWindow w)
        {
            if (w.Minimized && (w.Placement.flags & Native.WPF_RESTORETOMAXIMIZED) != 0)
            {
                w.Minimized = false;
                w.Placement.showCmd = Native.SW_SHOWMAXIMIZED;
                w.WindowRect = Rectangle.Inflate(Monitor, 8, 8);
                return;
            }
            w.Minimized = false;
            w.Placement.showCmd = Native.SW_SHOWNORMAL;
            w.Placement.flags &= ~Native.WPF_RESTORETOMAXIMIZED;
            w.WindowRect = w.Placement.rcNormalPosition.ToRectangle();
        }

        public bool Activate(IntPtr hwnd)
        {
            Activations.Add(hwnd);
            Foreground = hwnd;
            return Find(hwnd) != null;
        }

        public IntPtr GetForegroundWindow() => Foreground;
    }
}
