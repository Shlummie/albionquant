using System;
using System.Collections.Generic;
using System.Drawing;

namespace AlbionMultiboxer
{
    /// <summary>
    /// The window operations the app performs. <see cref="Win32Windows"/> is the real implementation;
    /// tests drive <see cref="ClientTracker"/> and <see cref="WindowMover"/> through fakes.
    /// </summary>
    public interface INativeWindows
    {
        /// <summary>Id of this process, so our own windows are never treated as clients.</summary>
        int CurrentProcessId { get; }

        /// <summary>Ids of running <c>Albion-Online</c> processes (ids only, no process handle).</summary>
        IReadOnlyList<int> GetAlbionProcessIds();

        /// <summary>Top-level windows in EnumWindows (z-) order.</summary>
        IReadOnlyList<IntPtr> EnumTopLevelWindows();

        string GetClassName(IntPtr hwnd);
        string GetWindowText(IntPtr hwnd);
        int GetWindowProcessId(IntPtr hwnd);
        bool IsWindow(IntPtr hwnd);
        bool IsVisible(IntPtr hwnd);
        bool IsMinimized(IntPtr hwnd);
        IntPtr GetOwner(IntPtr hwnd);

        /// <summary>GWL_STYLE, read only.</summary>
        long GetStyle(IntPtr hwnd);

        bool TryGetWindowRect(IntPtr hwnd, out Rectangle rect);

        /// <summary>The visible frame (DWMWA_EXTENDED_FRAME_BOUNDS), without the invisible resize borders.</summary>
        bool TryGetExtendedFrameBounds(IntPtr hwnd, out Rectangle rect);

        bool TryGetClientSize(IntPtr hwnd, out Size size);

        /// <summary>Bounds of the monitor the window is on.</summary>
        Rectangle GetMonitorBounds(IntPtr hwnd);

        bool TryGetPlacement(IntPtr hwnd, out WINDOWPLACEMENT placement);
        bool SetPlacement(IntPtr hwnd, WINDOWPLACEMENT placement);

        /// <summary>SetWindowPos without activation or z-order change; position only when <paramref name="resize"/> is false.</summary>
        bool SetWindowBounds(IntPtr hwnd, Rectangle bounds, bool resize);

        /// <summary>ShowWindow(SW_RESTORE), synchronous: the caller needs the restored rect right after.</summary>
        void Restore(IntPtr hwnd);

        /// <summary>ShowWindowAsync(SW_RESTORE): returns at once even if the game's thread is busy.</summary>
        void RestoreAsync(IntPtr hwnd);

        /// <summary>SetForegroundWindow, then an asynchronous raise to the top of the z-order (never blocks on the game).</summary>
        bool Activate(IntPtr hwnd);

        IntPtr GetForegroundWindow();
    }
}
