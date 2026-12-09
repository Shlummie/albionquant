using System;
using System.Collections.Generic;
using System.Diagnostics;
using System.Drawing;
using System.Runtime.InteropServices;
using System.Text;
using System.Windows.Forms;

namespace AlbionMultiboxer
{
    /// <summary>Real <see cref="INativeWindows"/> over the allow-listed Win32 calls in <see cref="Native"/>.</summary>
    public sealed class Win32Windows : INativeWindows
    {
        public const string AlbionProcessName = "Albion-Online";

        public Win32Windows()
        {
            using (var self = Process.GetCurrentProcess())
                CurrentProcessId = self.Id;
        }

        public int CurrentProcessId { get; }

        public IReadOnlyList<int> GetAlbionProcessIds()
        {
            var ids = new List<int>();
            Process[] processes;
            try
            {
                processes = Process.GetProcessesByName(AlbionProcessName);
            }
            catch (InvalidOperationException)
            {
                return ids;
            }
            foreach (var p in processes)
            {
                ids.Add(p.Id);
                p.Dispose();
            }
            return ids;
        }

        public IReadOnlyList<IntPtr> EnumTopLevelWindows()
        {
            var list = new List<IntPtr>();
            Native.EnumWindows((h, _) => { list.Add(h); return true; }, IntPtr.Zero);
            return list;
        }

        public string GetClassName(IntPtr hwnd)
        {
            var sb = new StringBuilder(256);
            return Native.GetClassName(hwnd, sb, sb.Capacity) > 0 ? sb.ToString() : string.Empty;
        }

        public string GetWindowText(IntPtr hwnd)
        {
            var sb = new StringBuilder(256);
            return Native.GetWindowText(hwnd, sb, sb.Capacity) > 0 ? sb.ToString() : string.Empty;
        }

        public int GetWindowProcessId(IntPtr hwnd)
        {
            Native.GetWindowThreadProcessId(hwnd, out uint pid);
            return unchecked((int)pid);
        }

        public bool IsWindow(IntPtr hwnd) => hwnd != IntPtr.Zero && Native.IsWindow(hwnd);

        public bool IsVisible(IntPtr hwnd) => Native.IsWindowVisible(hwnd);

        public bool IsMinimized(IntPtr hwnd) => Native.IsIconic(hwnd);

        public IntPtr GetOwner(IntPtr hwnd) => Native.GetWindow(hwnd, Native.GW_OWNER);

        public long GetStyle(IntPtr hwnd) => Native.GetWindowLongPtr(hwnd, Native.GWL_STYLE);

        public bool TryGetWindowRect(IntPtr hwnd, out Rectangle rect)
        {
            if (Native.GetWindowRect(hwnd, out var r))
            {
                rect = r.ToRectangle();
                return true;
            }
            rect = Rectangle.Empty;
            return false;
        }

        public bool TryGetExtendedFrameBounds(IntPtr hwnd, out Rectangle rect)
        {
            int hr = Native.DwmGetWindowAttribute(hwnd, Native.DWMWA_EXTENDED_FRAME_BOUNDS, out var r, Marshal.SizeOf(typeof(Native.RECT)));
            if (hr == 0)
            {
                rect = r.ToRectangle();
                return rect.Width > 0 && rect.Height > 0;
            }
            rect = Rectangle.Empty;
            return false;
        }

        public bool TryGetClientSize(IntPtr hwnd, out Size size)
        {
            if (Native.GetClientRect(hwnd, out var r) && r.Right > 0 && r.Bottom > 0)
            {
                size = new Size(r.Right - r.Left, r.Bottom - r.Top);
                return true;
            }
            size = Size.Empty;
            return false;
        }

        public Rectangle GetMonitorBounds(IntPtr hwnd) => Screen.FromHandle(hwnd).Bounds;

        public bool TryGetPlacement(IntPtr hwnd, out WINDOWPLACEMENT placement)
        {
            placement = WINDOWPLACEMENT.Create();
            return Native.GetWindowPlacement(hwnd, ref placement);
        }

        public bool SetPlacement(IntPtr hwnd, WINDOWPLACEMENT placement)
        {
            placement.length = Marshal.SizeOf(typeof(WINDOWPLACEMENT));
            return Native.SetWindowPlacement(hwnd, ref placement);
        }

        public bool SetWindowBounds(IntPtr hwnd, Rectangle bounds, bool resize)
        {
            uint flags = Native.SWP_NOZORDER | Native.SWP_NOOWNERZORDER | Native.SWP_NOACTIVATE | Native.SWP_ASYNCWINDOWPOS;
            if (!resize)
                flags |= Native.SWP_NOSIZE;
            return Native.SetWindowPos(hwnd, IntPtr.Zero, bounds.X, bounds.Y, bounds.Width, bounds.Height, flags);
        }

        public void Restore(IntPtr hwnd) => Native.ShowWindow(hwnd, Native.SW_RESTORE);

        public void RestoreAsync(IntPtr hwnd) => Native.ShowWindowAsync(hwnd, Native.SW_RESTORE);

        public bool Activate(IntPtr hwnd)
        {
            bool ok = Native.SetForegroundWindow(hwnd);
            Native.SetWindowPos(hwnd, Native.HWND_TOP, 0, 0, 0, 0,
                Native.SWP_NOMOVE | Native.SWP_NOSIZE | Native.SWP_ASYNCWINDOWPOS);
            return ok;
        }

        public IntPtr GetForegroundWindow() => Native.GetForegroundWindow();
    }
}
