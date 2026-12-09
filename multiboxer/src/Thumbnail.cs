using System;
using System.Drawing;

namespace AlbionMultiboxer
{
    /// <summary>
    /// One DWM live thumbnail of <see cref="Source"/> drawn onto a top-level form. DWM composes the
    /// thumbnail on top of the form's content, so the destination rect must be kept free of controls.
    /// </summary>
    public sealed class Thumbnail : IDisposable
    {
        private readonly IntPtr _destination;
        private IntPtr _handle;
        private Rectangle _lastRect;
        private bool _lastVisible;
        private byte _lastOpacity;
        private bool _lastClientOnly;
        private bool _hasLast;

        public Thumbnail(IntPtr destinationForm, IntPtr source)
        {
            _destination = destinationForm;
            Source = source;
            Register();
        }

        public IntPtr Source { get; }

        public bool IsRegistered => _handle != IntPtr.Zero;

        /// <summary>Moves/shows/hides the thumbnail. Re-registers once if DWM rejects the update.</summary>
        public bool Update(Rectangle destination, bool visible, byte opacity = 255, bool clientAreaOnly = true)
        {
            if (_hasLast && _handle != IntPtr.Zero && destination == _lastRect && visible == _lastVisible
                && opacity == _lastOpacity && clientAreaOnly == _lastClientOnly)
                return true;

            bool ok = Apply(destination, visible, opacity, clientAreaOnly);
            if (!ok)
            {
                Unregister();
                Register();
                ok = Apply(destination, visible, opacity, clientAreaOnly);
            }
            _hasLast = ok;
            _lastRect = destination;
            _lastVisible = visible;
            _lastOpacity = opacity;
            _lastClientOnly = clientAreaOnly;
            return ok;
        }

        public void Hide()
        {
            if (_handle != IntPtr.Zero && (!_hasLast || _lastVisible))
                Update(_lastRect, false, _lastOpacity, _lastClientOnly);
        }

        /// <summary>Size of the source window as DWM sees it, or empty.</summary>
        public Size QuerySourceSize()
        {
            if (_handle == IntPtr.Zero)
                return Size.Empty;
            return Native.DwmQueryThumbnailSourceSize(_handle, out var size) == 0 ? new Size(size.cx, size.cy) : Size.Empty;
        }

        public void Dispose()
        {
            Unregister();
        }

        private bool Apply(Rectangle destination, bool visible, byte opacity, bool clientAreaOnly)
        {
            if (_handle == IntPtr.Zero)
                return false;
            var props = new Native.DWM_THUMBNAIL_PROPERTIES
            {
                dwFlags = Native.DWM_TNP_RECTDESTINATION | Native.DWM_TNP_VISIBLE | Native.DWM_TNP_OPACITY | Native.DWM_TNP_SOURCECLIENTAREAONLY,
                rcDestination = new Native.RECT(destination),
                opacity = opacity,
                fVisible = visible && destination.Width > 0 && destination.Height > 0,
                fSourceClientAreaOnly = clientAreaOnly,
            };
            return Native.DwmUpdateThumbnailProperties(_handle, ref props) == 0;
        }

        private void Register()
        {
            if (_destination == IntPtr.Zero || Source == IntPtr.Zero)
                return;
            if (Native.DwmRegisterThumbnail(_destination, Source, out var h) == 0)
                _handle = h;
        }

        private void Unregister()
        {
            if (_handle != IntPtr.Zero)
            {
                Native.DwmUnregisterThumbnail(_handle);
                _handle = IntPtr.Zero;
            }
            _hasLast = false;
        }
    }
}
