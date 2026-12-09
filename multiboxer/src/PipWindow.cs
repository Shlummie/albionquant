using System;
using System.Drawing;
using System.Windows.Forms;

namespace AlbionMultiboxer
{
    /// <summary>
    /// Picture-in-picture preview of one inactive client: small, topmost, borderless tool window that
    /// never takes focus. DWM draws the live thumbnail above the label strip; a click activates the client.
    /// </summary>
    internal sealed class PipWindow : Form
    {
        private readonly ContextMenuStrip _menu;
        private Thumbnail? _thumbnail;
        private string _label = string.Empty;
        private string _hint = string.Empty;
        private byte _opacity = 230;
        private int _labelHeight;
        private Font _font;
        private int _fontDpi = 96;

        public PipWindow(IntPtr client)
        {
            Client = client;
            FormBorderStyle = FormBorderStyle.None;
            ShowInTaskbar = false;
            StartPosition = FormStartPosition.Manual;
            BackColor = Theme.Raised;
            ForeColor = Theme.Text;
            DoubleBuffered = true;
            AutoScaleMode = AutoScaleMode.None;
            Text = "Albion Multiboxer preview";
            _font = Theme.Font(12, 96);
            Cursor = Cursors.Hand;

            _menu = new ContextMenuStrip();
            _menu.Items.Add("Show multiboxer", null, (s, e) => ShowMultiboxerRequested?.Invoke(this, EventArgs.Empty));
            _menu.Items.Add("Grid layout", null, (s, e) => GridLayoutRequested?.Invoke(this, EventArgs.Empty));
        }

        public IntPtr Client { get; }

        public event EventHandler? ActivateRequested;
        public event EventHandler? ShowMultiboxerRequested;
        public event EventHandler? GridLayoutRequested;

        // Topmost comes from WS_EX_TOPMOST below. The TopMost property is deliberately not used: WinForms
        // re-applies it with SetWindowPos without SWP_NOACTIVATE and focuses topmost forms when shown.
        protected override bool ShowWithoutActivation => true;

        protected override CreateParams CreateParams
        {
            get
            {
                var cp = base.CreateParams;
                cp.ExStyle |= Native.WS_EX_TOOLWINDOW | Native.WS_EX_NOACTIVATE | Native.WS_EX_TOPMOST;
                return cp;
            }
        }

        /// <summary>Updates bounds, label, opacity and the thumbnail. <paramref name="labelHeight"/> is in physical px.</summary>
        public void Apply(Rectangle bounds, string label, string hint, double opacity, int labelHeight, int dpi)
        {
            _label = label;
            _hint = hint;
            _opacity = (byte)Math.Round(Math.Max(0, Math.Min(1, opacity)) * 255);
            _labelHeight = labelHeight;
            if (_fontDpi != dpi)
            {
                _fontDpi = dpi;
                _font.Dispose();
                _font = Theme.Font(12, dpi);
            }
            if (Bounds != bounds)
                Bounds = bounds;
            UpdateThumbnail();
            Invalidate();
        }

        private void UpdateThumbnail()
        {
            if (!IsHandleCreated)
                return;
            _thumbnail ??= new Thumbnail(Handle, Client);
            var dest = new Rectangle(0, 0, ClientSize.Width, Math.Max(0, ClientSize.Height - _labelHeight));
            _thumbnail.Update(dest, true, _opacity);
        }

        protected override void OnHandleCreated(EventArgs e)
        {
            base.OnHandleCreated(e);
            UpdateThumbnail();
        }

        protected override void OnResize(EventArgs e)
        {
            base.OnResize(e);
            UpdateThumbnail();
            Invalidate();
        }

        protected override void WndProc(ref Message m)
        {
            if (m.Msg == Native.WM_MOUSEACTIVATE)
            {
                m.Result = (IntPtr)Native.MA_NOACTIVATE;
                return;
            }
            base.WndProc(ref m);
        }

        protected override void OnMouseUp(MouseEventArgs e)
        {
            base.OnMouseUp(e);
            if (e.Button == MouseButtons.Left)
                ActivateRequested?.Invoke(this, EventArgs.Empty);
            else if (e.Button == MouseButtons.Right)
            {
                // A menu from a never-activated process does not close when the user clicks elsewhere;
                // making our own PiP foreground first (as NotifyIcon does) lets it dismiss normally.
                Native.SetForegroundWindow(Handle);
                _menu.Show(this, e.Location);
            }
        }

        /// <summary>The layout code owns PiP size and position; never let WinForms rescale it on a DPI change.</summary>
        protected override void OnDpiChanged(DpiChangedEventArgs e)
        {
            e.Cancel = true;
            base.OnDpiChanged(e);
        }

        protected override void OnPaint(PaintEventArgs e)
        {
            base.OnPaint(e);
            var g = e.Graphics;
            var strip = new Rectangle(0, ClientSize.Height - _labelHeight, ClientSize.Width, _labelHeight);
            using (var bg = new SolidBrush(Theme.Panel))
                g.FillRectangle(bg, strip);
            int pad = Math.Max(4, _labelHeight / 4);
            var textRect = new Rectangle(strip.X + pad, strip.Y, strip.Width - 2 * pad, strip.Height);
            TextRenderer.DrawText(g, _label, _font, textRect, Theme.Text,
                TextFormatFlags.Left | TextFormatFlags.VerticalCenter | TextFormatFlags.EndEllipsis | TextFormatFlags.NoPrefix);
            if (_hint.Length > 0)
            {
                TextRenderer.DrawText(g, _hint, _font, textRect, Theme.Muted,
                    TextFormatFlags.Right | TextFormatFlags.VerticalCenter | TextFormatFlags.NoPrefix);
            }
            using (var pen = new Pen(Theme.Line))
                g.DrawRectangle(pen, 0, 0, ClientSize.Width - 1, ClientSize.Height - 1);
        }

        protected override void Dispose(bool disposing)
        {
            if (disposing)
            {
                _thumbnail?.Dispose();
                _thumbnail = null;
                _menu.Dispose();
                _font.Dispose();
            }
            base.Dispose(disposing);
        }
    }
}
