using System;
using System.Collections.Generic;
using System.ComponentModel;
using System.Drawing;
using System.IO;
using System.Linq;
using System.Runtime.InteropServices;
using System.Windows.Forms;
using LayoutMath = AlbionMultiboxer.Layout;

namespace AlbionMultiboxer
{
    /// <summary>
    /// The multiboxer window: live previews of every client (DWM thumbnails drawn onto this form),
    /// layouts, hotkeys and the Black Market panel. It never sends input to Albion.
    /// </summary>
    internal sealed class MainForm : Form
    {
        private const int CaptionAt96 = 26;
        private const int GapAt96 = 10;
        private const int PadAt96 = 12;
        private const int PipLabelAt96 = 24;
        private const int RefreshMs = 60000;
        private const int StartingRefreshMs = 5000;

        private static readonly string[] LayoutNames = { "Grid", "Stage", "Picture-in-picture" };
        private static readonly LayoutKind[] LayoutKinds = { LayoutKind.Grid, LayoutKind.Stage, LayoutKind.Pip };

        private readonly INativeWindows _native;
        private readonly ClientTracker _tracker;
        private readonly WindowMover _mover;
        private readonly SettingsStore _store;
        private readonly SiphonedClient _siphoned;
        private MultiboxerSettings _settings;

        private readonly Dictionary<IntPtr, Thumbnail> _thumbs = new Dictionary<IntPtr, Thumbnail>();
        private readonly Dictionary<IntPtr, PipWindow> _pips = new Dictionary<IntPtr, PipWindow>();
        private readonly Dictionary<IntPtr, Size> _sourceSizes = new Dictionary<IntPtr, Size>();
        private readonly HashSet<IntPtr> _minimized = new HashSet<IntPtr>();
        private readonly HashSet<IntPtr> _fullScreenWarned = new HashSet<IntPtr>();
        private readonly HashSet<HotkeyAction> _registered = new HashSet<HotkeyAction>();
        private readonly List<Hit> _hits = new List<Hit>();
        private StageResult? _stage;
        private IntPtr _active;

        private readonly FlowLayoutPanel _top;
        private readonly Label _titleLabel;
        private readonly Label _countLabel;
        private readonly Label _layoutLabel;
        private readonly ComboBox _layoutCombo;
        private readonly Button _restoreButton;
        private readonly Button _bmButton;
        private readonly Button _settingsButton;
        private readonly PreviewSurface _surface;
        private readonly BmPanel _bm;
        private readonly FlowLayoutPanel _bottom;
        private readonly Label _statusLabel;
        private readonly Label _footerLabel;

        private readonly Timer _scanTimer;
        private readonly Timer _foregroundTimer;
        private readonly Timer _stageTimer;
        private readonly Timer _bmTimer;
        private readonly Timer _transientTimer;
        private readonly Timer _correctionTimer;
        private StageCorrection? _pendingCorrection;

        private Font _font;
        private Font _bold;
        private Font _small;
        private Font _titleFont;
        private Font _emptyFont;
        private int _fontDpi; // DPI the fonts above were built for; 0 = constructor placeholders

        private string _hotkeyProblem = string.Empty;
        private string _transient = string.Empty;
        private string? _loadProblem;
        private SiphonedSnapshot? _snapshot;
        private bool _siphonedBusy;
        private bool _refreshAgain;
        private DateTime _fastRefreshUntil;
        private bool _closing;
        private bool _updatingCombo;

        public MainForm()
        {
            _native = new Win32Windows();
            _tracker = new ClientTracker(_native);
            _mover = new WindowMover(_native);
            Program.Mover = _mover;
            var exeDir = AppDomain.CurrentDomain.BaseDirectory;
            _store = SettingsStore.ForApplication(exeDir);
            _settings = _store.Load();
            _loadProblem = _store.LoadProblem;
            _siphoned = new SiphonedClient(SiphonedPaths.FindRoot(exeDir));

            Text = "Albion Multiboxer";
            AutoScaleMode = AutoScaleMode.None;
            BackColor = Theme.Background;
            ForeColor = Theme.Text;
            StartPosition = FormStartPosition.Manual;
            _font = Theme.Font(14, 96);
            _bold = Theme.Font(14, 96, FontStyle.Bold);
            _small = Theme.Font(12, 96);
            _titleFont = Theme.Font(18, 96, FontStyle.Bold);
            _emptyFont = Theme.Font(16, 96);

            _scanTimer = new Timer { Interval = 1000 };
            _scanTimer.Tick += (s, e) => ScanClients();
            _foregroundTimer = new Timer { Interval = 250 };
            _foregroundTimer.Tick += (s, e) => PollForeground();
            _stageTimer = new Timer { Interval = 100 };
            _stageTimer.Tick += (s, e) => { _stageTimer.Stop(); ReplaceStageClient(); };
            _bmTimer = new Timer { Interval = RefreshMs };
            _bmTimer.Tick += (s, e) => RefreshSiphoned();
            _transientTimer = new Timer { Interval = 15000 };
            _transientTimer.Tick += (s, e) => { _transientTimer.Stop(); _transient = string.Empty; UpdateStatus(); };
            _correctionTimer = new Timer { Interval = 250 };
            _correctionTimer.Tick += (s, e) => RunStageCorrection();

            _surface = new PreviewSurface { Dock = DockStyle.Fill, BackColor = Theme.Background };
            _surface.Paint += OnSurfacePaint;
            _surface.MouseClick += OnSurfaceClick;
            _surface.MouseDoubleClick += OnSurfaceDoubleClick;
            _surface.MouseMove += OnSurfaceMouseMove;
            _surface.Resize += (s, e) => { Relayout(); ScheduleStagePlacement(); };

            _bm = new BmPanel { Dock = DockStyle.Right, Visible = _settings.BmPanelVisible };
            _bm.RefreshRequested += (s, e) => RefreshSiphoned();
            _bm.StartSiphonedRequested += (s, e) => StartSiphoned();
            _bm.RowClicked += OnBmRowClicked;
            _bm.TargetChanged += (s, slot) => { _settings.BmTargetSlot = slot; SaveSettings(); };

            _bottom = new FlowLayoutPanel
            {
                Dock = DockStyle.Bottom,
                FlowDirection = FlowDirection.TopDown,
                WrapContents = false,
                AutoSize = true,
                AutoSizeMode = AutoSizeMode.GrowAndShrink,
                BackColor = Theme.Raised,
            };
            _statusLabel = new Label { AutoSize = true, ForeColor = Theme.Text, Text = string.Empty };
            _footerLabel = new Label
            {
                AutoSize = true,
                ForeColor = Theme.Muted,
                Text = "You control every client yourself. The multiboxer never sends keys or clicks to Albion.",
            };
            _bottom.Controls.Add(_statusLabel);
            _bottom.Controls.Add(_footerLabel);

            _top = new FlowLayoutPanel
            {
                Dock = DockStyle.Top,
                WrapContents = true,
                AutoSize = true,
                AutoSizeMode = AutoSizeMode.GrowAndShrink,
                BackColor = Theme.Panel,
            };
            _titleLabel = new Label { Text = "Albion Multiboxer", AutoSize = true, ForeColor = Theme.Text, Anchor = AnchorStyles.Left };
            _countLabel = new Label { Text = "No clients", AutoSize = true, ForeColor = Theme.Muted, Anchor = AnchorStyles.Left };
            _layoutLabel = new Label { Text = "Layout", AutoSize = true, ForeColor = Theme.Muted, Anchor = AnchorStyles.Left };
            _layoutCombo = new ComboBox { Anchor = AnchorStyles.Left };
            Theme.StyleCombo(_layoutCombo);
            _layoutCombo.Items.AddRange(LayoutNames);
            _layoutCombo.SelectedIndexChanged += OnLayoutComboChanged;
            _restoreButton = new Button { Text = "Restore windows", AutoSize = true, Anchor = AnchorStyles.Left };
            _restoreButton.Click += (s, e) => RestoreWindows(true);
            _bmButton = new Button { Text = "Black Market", AutoSize = true, Anchor = AnchorStyles.Left };
            _bmButton.Click += (s, e) => ToggleBmPanel();
            _settingsButton = new Button { Text = "Settings", AutoSize = true, Anchor = AnchorStyles.Left };
            _settingsButton.Click += (s, e) => OpenSettings();
            foreach (var b in new[] { _restoreButton, _bmButton, _settingsButton })
                Theme.StyleButton(b);
            _top.Controls.AddRange(new Control[] { _titleLabel, _countLabel, _layoutLabel, _layoutCombo, _restoreButton, _bmButton, _settingsButton });

            // Dock order: the last added control takes the outer edge first.
            Controls.Add(_surface);
            Controls.Add(_bm);
            Controls.Add(_bottom);
            Controls.Add(_top);

            _tracker.Changed += (s, e) => OnClientsChanged();

            ApplyMetrics();
            ApplySavedBounds();
            SelectLayoutCombo(_settings.Layout);
            UpdateBmButton();
            UpdateBmTargets(); // the first scan raises no change when no client runs, so fill the picker now
            UpdateStatus();
        }

        private LayoutKind CurrentLayout => _settings.Layout;

        private int S(int v) => Theme.Scale(v, DeviceDpi);

        // ---------------------------------------------------------------- lifecycle

        protected override void OnHandleCreated(EventArgs e)
        {
            base.OnHandleCreated(e);
            ApplyMetrics(); // DeviceDpi is only exact once the window exists on its monitor.
            RegisterHotkeys();
            Relayout(); // thumbnails belong to the old handle; re-register them on the new one
        }

        protected override void OnHandleDestroyed(EventArgs e)
        {
            UnregisterHotkeys();
            foreach (var t in _thumbs.Values)
                t.Dispose();
            _thumbs.Clear();
            base.OnHandleDestroyed(e);
        }

        protected override void OnShown(EventArgs e)
        {
            base.OnShown(e);
            ScanClients();
            var fg = _native.GetForegroundWindow();
            if (_tracker.FindByHandle(fg) != null)
                _active = fg;
            else if (_tracker.Clients.Count > 0)
                _active = _tracker.Clients[0].Handle;
            Relayout();
            _scanTimer.Start();
            _foregroundTimer.Start();
            _bmTimer.Start();
            RefreshSiphoned();
        }

        protected override void OnFormClosing(FormClosingEventArgs e)
        {
            base.OnFormClosing(e);
            if (e.Cancel)
                return;
            _closing = true;
            _scanTimer.Stop();
            _foregroundTimer.Stop();
            _stageTimer.Stop();
            _bmTimer.Stop();
            _mover.RestoreAll();
            SaveBoundsToSettings();
            SaveSettings();
            foreach (var p in _pips.Values.ToList())
                p.Close();
            _pips.Clear();
        }

        protected override void OnDpiChanged(DpiChangedEventArgs e)
        {
            base.OnDpiChanged(e);
            ApplyMetrics();
            Relayout();
        }

        protected override void OnMove(EventArgs e)
        {
            base.OnMove(e);
            ScheduleStagePlacement();
        }

        protected override void WndProc(ref Message m)
        {
            if (m.Msg == Native.WM_HOTKEY)
            {
                int id = m.WParam.ToInt32();
                if (Enum.IsDefined(typeof(HotkeyAction), id))
                    OnHotkey((HotkeyAction)id);
                return;
            }
            base.WndProc(ref m);
        }

        protected override void Dispose(bool disposing)
        {
            if (disposing)
            {
                foreach (var t in new[] { _scanTimer, _foregroundTimer, _stageTimer, _bmTimer, _transientTimer, _correctionTimer })
                    t.Dispose();
                foreach (var th in _thumbs.Values)
                    th.Dispose();
                _thumbs.Clear();
                foreach (var p in _pips.Values)
                    p.Dispose();
                _pips.Clear();
                _font.Dispose();
                _bold.Dispose();
                _small.Dispose();
                _titleFont.Dispose();
                _emptyFont.Dispose();
            }
            base.Dispose(disposing);
        }

        private void ApplyMetrics()
        {
            int dpi = DeviceDpi;
            if (dpi != _fontDpi)
            {
                // Create the new fonts, hand them to every control, and only then dispose the old ones:
                // a control must never be left holding a disposed font.
                var old = new[] { _font, _bold, _small, _titleFont, _emptyFont };
                _font = Theme.Font(14, dpi);
                _bold = Theme.Font(14, dpi, FontStyle.Bold);
                _small = Theme.Font(12, dpi);
                _titleFont = Theme.Font(18, dpi, FontStyle.Bold);
                _emptyFont = Theme.Font(16, dpi);
                Font = _font;
                _titleLabel.Font = _titleFont;
                _countLabel.Font = _font;
                _layoutLabel.Font = _font;
                _layoutCombo.Font = _font;
                foreach (var b in new[] { _restoreButton, _bmButton, _settingsButton })
                    b.Font = _font;
                _statusLabel.Font = _font;
                _footerLabel.Font = _small;
                _fontDpi = dpi;
                foreach (var f in old)
                    f.Dispose();
                _surface.Invalidate();
            }
            _layoutCombo.Width = S(190);
            foreach (var b in new[] { _restoreButton, _bmButton, _settingsButton })
            {
                b.Padding = new Padding(S(6), S(2), S(6), S(2));
                b.Margin = new Padding(S(4), S(8), S(4), S(8));
            }
            foreach (var l in new Control[] { _titleLabel, _countLabel, _layoutLabel, _layoutCombo })
                l.Margin = new Padding(S(8), S(12), S(8), S(8));
            _top.Padding = new Padding(S(8), S(2), S(8), S(2));
            _statusLabel.Margin = new Padding(S(6), S(6), S(6), S(2));
            _footerLabel.Margin = new Padding(S(6), S(2), S(6), S(6));
            _bottom.Padding = new Padding(S(6), 0, S(6), 0);
            _bm.Width = S(BmPanel.WidthAt96);
            _bm.ApplyDpi(dpi);
            MinimumSize = new Size(S(640), S(420));
        }

        private void ApplySavedBounds()
        {
            var saved = _settings.MainWindow;
            if (saved != null)
            {
                var rect = new Rectangle(saved.X, saved.Y, saved.Width, saved.Height);
                // Only when its title bar can still be grabbed (monitors may have been rearranged or unplugged).
                if (LayoutMath.IsReachable(rect, Screen.AllScreens.Select(sc => sc.WorkingArea), S(32)))
                {
                    Bounds = rect;
                    if (saved.Maximized)
                        WindowState = FormWindowState.Maximized;
                    return;
                }
            }
            var wa = Screen.PrimaryScreen?.WorkingArea ?? new Rectangle(0, 0, 1280, 800);
            var size = new Size(Math.Min(S(1280), wa.Width - S(40)), Math.Min(S(820), wa.Height - S(40)));
            Bounds = new Rectangle(wa.X + (wa.Width - size.Width) / 2, wa.Y + (wa.Height - size.Height) / 2, size.Width, size.Height);
        }

        private void SaveBoundsToSettings()
        {
            var b = WindowState == FormWindowState.Normal ? Bounds : RestoreBounds;
            if (b.Width <= 0 || b.Height <= 0)
                return;
            _settings.MainWindow = new WindowBounds
            {
                X = b.X,
                Y = b.Y,
                Width = b.Width,
                Height = b.Height,
                Maximized = WindowState == FormWindowState.Maximized || (WindowState == FormWindowState.Minimized && RestoresToMaximized()),
            };
        }

        /// <summary>True when our own (minimised) window goes back to maximised when restored.</summary>
        private bool RestoresToMaximized()
        {
            var p = WINDOWPLACEMENT.Create();
            return IsHandleCreated && Native.GetWindowPlacement(Handle, ref p) && (p.flags & Native.WPF_RESTORETOMAXIMIZED) != 0;
        }

        private void SaveSettings()
        {
            try
            {
                _store.Save(_settings);
            }
            catch (Exception ex) when (ex is IOException || ex is UnauthorizedAccessException)
            {
                ShowTransient("Could not save settings: " + ex.Message);
            }
        }

        // ---------------------------------------------------------------- clients

        private void ScanClients()
        {
            if (_closing)
                return;
            _tracker.Scan(); // raises Changed (and a relayout) when the set of clients changed
            bool needLayout = false;
            foreach (var c in _tracker.Clients)
            {
                bool minimized = _native.IsMinimized(c.Handle);
                if (minimized ? _minimized.Add(c.Handle) : _minimized.Remove(c.Handle))
                    needLayout = true;
                if (!minimized && _native.TryGetClientSize(c.Handle, out var size))
                {
                    if (!_sourceSizes.TryGetValue(c.Handle, out var old) || old != size)
                    {
                        _sourceSizes[c.Handle] = size;
                        needLayout = true;
                    }
                }
            }
            if (needLayout)
                Relayout();
        }

        private void OnClientsChanged()
        {
            var present = new HashSet<IntPtr>(_tracker.Clients.Select(c => c.Handle));
            foreach (var gone in _thumbs.Keys.Where(h => !present.Contains(h)).ToList())
            {
                _thumbs[gone].Dispose();
                _thumbs.Remove(gone);
            }
            foreach (var gone in _sourceSizes.Keys.Where(h => !present.Contains(h)).ToList())
                _sourceSizes.Remove(gone);
            _minimized.RemoveWhere(h => !present.Contains(h));
            _fullScreenWarned.RemoveWhere(h => !present.Contains(h));
            _mover.ForgetClosed();
            if (!present.Contains(_active))
                _active = _tracker.Clients.Count > 0 ? _tracker.Clients[0].Handle : IntPtr.Zero;

            int n = _tracker.Clients.Count;
            _countLabel.Text = n == 0 ? "No clients" : n == 1 ? "1 client" : n + " clients";
            UpdateBmTargets();
            Relayout();
        }

        private void PollForeground()
        {
            if (_closing)
                return;
            var fg = _native.GetForegroundWindow();
            if (fg != _active && _tracker.FindByHandle(fg) != null)
            {
                _active = fg;
                Relayout();
            }
        }

        private AlbionClient? ActiveClient => _tracker.FindByHandle(_active);

        private string SlotTitle(AlbionClient c)
        {
            if (!c.HasSlot)
                return "No slot · Client";
            var label = _settings.GetLabel(c.Slot);
            return c.Slot + " · " + (label.Length > 0 ? label : "Client");
        }

        private string HotkeyHint(AlbionClient c)
        {
            if (!c.HasSlot)
                return string.Empty;
            var action = Hotkeys.SlotAction(c.Slot);
            return _registered.Contains(action) && _settings.Hotkeys.TryGetValue(action, out var hk) ? hk : string.Empty;
        }

        private Size SourceSize(IntPtr h) => _sourceSizes.TryGetValue(h, out var s) ? s : LayoutMath.DefaultSource;

        /// <summary>Brings a client to the front. Stage layout moves it onto the stage first.</summary>
        private void ActivateClient(AlbionClient? client)
        {
            if (client == null || !_native.IsWindow(client.Handle))
                return;
            var h = client.Handle;
            if (CurrentLayout == LayoutKind.Stage && _stage != null)
            {
                if (_active != h)
                {
                    _active = h;
                    Relayout();
                }
                PlaceOnStage(client);
            }
            else if (_native.IsMinimized(h))
            {
                _native.RestoreAsync(h); // posted: a busy game cannot freeze the multiboxer
            }
            _native.Activate(h);
            if (_active != h)
            {
                _active = h;
                Relayout();
            }
            else
            {
                _surface.Invalidate();
            }
        }

        private void PlaceOnStage(AlbionClient client)
        {
            if (_stage == null || _stage.StageRect.Width <= 0 || _stage.StageRect.Height <= 0)
                return;
            var screenRect = _surface.RectangleToScreen(_stage.StageRect);
            bool fit = _settings.StageFit;
            var result = _mover.PlaceOnStage(client.Handle, screenRect, fit);
            var n = client.HasSlot ? client.Slot.ToString() : string.Empty;
            switch (result)
            {
                case PlaceResult.Moved:
                    // One correction pass once the (asynchronous) move has landed, for monitors with another DPI.
                    _pendingCorrection = new StageCorrection(client.Handle, screenRect, fit);
                    _correctionTimer.Stop();
                    _correctionTimer.Start();
                    break;
                case PlaceResult.FullScreen:
                    if (_fullScreenWarned.Add(client.Handle))
                        ShowTransient("Client " + n + " is full screen. Set Albion's display mode to Windowed for the Stage layout.");
                    break;
                case PlaceResult.Failed:
                    if (_native.IsWindow(client.Handle))
                        ShowTransient("Windows did not let the multiboxer move client " + n + ".");
                    break;
            }
        }

        private void RunStageCorrection()
        {
            _correctionTimer.Stop();
            var pending = _pendingCorrection;
            _pendingCorrection = null;
            if (pending != null && CurrentLayout == LayoutKind.Stage && !_closing)
                _mover.CorrectStagePlacement(pending.Handle, pending.Stage, pending.Fit);
        }

        /// <summary>
        /// True when the client can be placed without being restored first. Restoring (SW_RESTORE) activates the
        /// game, which background re-placement must never do.
        /// </summary>
        private bool CanPlaceWithoutRestore(AlbionClient c)
        {
            if (_native.IsMinimized(c.Handle))
                return false;
            return !(_native.TryGetPlacement(c.Handle, out var p) && p.showCmd == Native.SW_SHOWMAXIMIZED);
        }

        private void ScheduleStagePlacement()
        {
            if (CurrentLayout != LayoutKind.Stage || _closing)
                return;
            _stageTimer.Stop();
            _stageTimer.Start();
        }

        /// <summary>Re-places the stage client after the form moved or resized (only if we placed it before,
        /// and never a minimized/maximized client, which would need an activating restore).</summary>
        private void ReplaceStageClient()
        {
            if (CurrentLayout != LayoutKind.Stage || WindowState == FormWindowState.Minimized)
                return;
            var c = ActiveClient;
            if (c != null && _mover.HasSaved(c.Handle) && CanPlaceWithoutRestore(c))
                PlaceOnStage(c);
        }

        private void ShowMultiboxer()
        {
            if (WindowState == FormWindowState.Minimized)
                Native.ShowWindow(Handle, Native.SW_RESTORE); // back to maximised if it was; WindowState = Normal would not
            Show();
            Activate();
            BringToFront();
        }

        private void CycleClient(int direction)
        {
            var list = _tracker.Clients;
            if (list.Count == 0)
                return;
            int index = -1;
            for (int i = 0; i < list.Count; i++)
            {
                if (list[i].Handle == _active)
                    index = i;
            }
            int next = index < 0 ? 0 : ((index + direction) % list.Count + list.Count) % list.Count;
            ActivateClient(list[next]);
        }

        // ---------------------------------------------------------------- layouts

        private void OnLayoutComboChanged(object? sender, EventArgs e)
        {
            if (_updatingCombo || _layoutCombo.SelectedIndex < 0)
                return;
            SetLayout(LayoutKinds[_layoutCombo.SelectedIndex]);
        }

        private void SelectLayoutCombo(LayoutKind kind)
        {
            _updatingCombo = true;
            _layoutCombo.SelectedIndex = Array.IndexOf(LayoutKinds, kind);
            _updatingCombo = false;
        }

        private void SetLayout(LayoutKind kind)
        {
            if (kind == CurrentLayout)
                return;
            var old = CurrentLayout;
            _settings.Layout = kind;
            SelectLayoutCombo(kind);
            SaveSettings();
            if (old == LayoutKind.Stage)
                RestoreWindows(false);
            Relayout();
            if (kind == LayoutKind.Stage && ActiveClient is AlbionClient c && CanPlaceWithoutRestore(c))
                PlaceOnStage(c);
        }

        private void RestoreWindows(bool report)
        {
            int n = _mover.RestoreAll();
            if (report)
                ShowTransient(n == 0 ? "No windows to restore." : n == 1 ? "Restored 1 window." : "Restored " + n + " windows.");
        }

        private void Relayout()
        {
            if (_closing)
                return;
            _hits.Clear();
            _stage = null;
            var clients = _tracker.Clients;
            int caption = S(CaptionAt96);
            int gap = S(GapAt96);
            var area = Rectangle.Inflate(_surface.ClientRectangle, -S(PadAt96), -S(PadAt96));
            var shown = new HashSet<IntPtr>();

            if (clients.Count > 0 && area.Width > 0 && area.Height > 0)
            {
                if (CurrentLayout == LayoutKind.Grid)
                {
                    var grid = LayoutMath.Grid(area, clients.Select(c => SourceSize(c.Handle)).ToList(), caption, gap);
                    for (int i = 0; i < clients.Count; i++)
                        _hits.Add(new Hit(clients[i], grid.Cells[i].Caption, grid.Cells[i].Preview, grid.Cells[i].Preview, false));
                }
                else if (CurrentLayout == LayoutKind.Stage)
                {
                    var stageClient = ActiveClient ?? clients[0];
                    var others = clients.Where(c => c.Handle != stageClient.Handle).ToList();
                    _stage = LayoutMath.Stage(area, SourceSize(stageClient.Handle), others.Select(c => SourceSize(c.Handle)).ToList(), caption, gap);
                    _hits.Add(new Hit(stageClient, _stage.StageCaption, _stage.StagePreview, _stage.StageRect, true));
                    for (int i = 0; i < others.Count; i++)
                    {
                        var cell = _stage.StripGrid.Cells[i];
                        _hits.Add(new Hit(others[i], cell.Caption, cell.Preview, cell.Preview, false));
                    }
                }
            }

            if (IsHandleCreated)
            {
                foreach (var hit in _hits)
                {
                    var h = hit.Client.Handle;
                    if (!_thumbs.TryGetValue(h, out var thumb))
                    {
                        thumb = new Thumbnail(Handle, h);
                        _thumbs[h] = thumb;
                    }
                    var dest = RectangleToClient(_surface.RectangleToScreen(hit.Preview));
                    thumb.Update(dest, !_minimized.Contains(h));
                    shown.Add(h);
                }
                foreach (var kv in _thumbs)
                {
                    if (!shown.Contains(kv.Key))
                        kv.Value.Hide();
                }
            }

            SyncPipWindows();
            _surface.Invalidate();
        }

        private void SyncPipWindows()
        {
            if (CurrentLayout != LayoutKind.Pip || _closing)
            {
                foreach (var p in _pips.Values)
                {
                    p.Close();
                    p.Dispose();
                }
                _pips.Clear();
                return;
            }

            var inactive = _tracker.Clients.Where(c => c.Handle != _active).ToList();
            foreach (var gone in _pips.Keys.Where(h => inactive.All(c => c.Handle != h)).ToList())
            {
                _pips[gone].Close();
                _pips[gone].Dispose();
                _pips.Remove(gone);
            }
            if (inactive.Count == 0)
                return;

            var monitorOf = _active != IntPtr.Zero ? _active : Handle;
            var workArea = Screen.FromHandle(monitorOf).WorkingArea;
            // PiPs live on the active client's monitor, which may have another DPI than the multiboxer's.
            int pipDpi = Native.MonitorDpi(monitorOf, DeviceDpi);
            int labelHeight = Theme.Scale(PipLabelAt96, pipDpi);
            var rects = LayoutMath.Pip(workArea, inactive.Select(c => SourceSize(c.Handle)).ToList(), Theme.Scale(_settings.PipWidth, pipDpi), labelHeight, _settings.PipCorner);
            for (int i = 0; i < inactive.Count; i++)
            {
                var c = inactive[i];
                if (!_pips.TryGetValue(c.Handle, out var pip))
                {
                    pip = new PipWindow(c.Handle);
                    // Deferred: activating re-stacks the PiP windows, which may close the one that was clicked.
                    var handle = c.Handle;
                    pip.ActivateRequested += (s, e) => BeginInvoke(new Action(() => ActivateClient(_tracker.FindByHandle(handle))));
                    pip.ShowMultiboxerRequested += (s, e) => BeginInvoke(new Action(ShowMultiboxer));
                    pip.GridLayoutRequested += (s, e) => BeginInvoke(new Action(() => { SetLayout(LayoutKind.Grid); ShowMultiboxer(); }));
                    _pips[c.Handle] = pip;
                }
                var state = _minimized.Contains(c.Handle) ? "Minimized" : HotkeyHint(c);
                pip.Apply(rects[i], SlotTitle(c), state, _settings.PipOpacity, labelHeight, pipDpi);
                if (!pip.Visible)
                    pip.Show();
            }
        }

        // ---------------------------------------------------------------- painting & mouse

        private void OnSurfacePaint(object? sender, PaintEventArgs e)
        {
            var g = e.Graphics;
            var rect = _surface.ClientRectangle;
            const TextFormatFlags center = TextFormatFlags.HorizontalCenter | TextFormatFlags.VerticalCenter | TextFormatFlags.WordBreak | TextFormatFlags.NoPrefix;

            if (CurrentLayout == LayoutKind.Pip)
            {
                var text = _tracker.Clients.Count == 0
                    ? "No Albion clients found. Start Albion Online — each client appears here."
                    : "Picture-in-picture is on: inactive clients float in the " + CornerText(_settings.PipCorner) +
                      " corner of the active client's monitor. Click one to switch; right-click it for options.";
                TextRenderer.DrawText(g, text, _emptyFont, Rectangle.Inflate(rect, -S(24), -S(24)), Theme.Muted, center);
                return;
            }
            if (_tracker.Clients.Count == 0)
            {
                TextRenderer.DrawText(g, "No Albion clients found. Start Albion Online — each client appears here.",
                    _emptyFont, Rectangle.Inflate(rect, -S(24), -S(24)), Theme.Muted, center);
                return;
            }

            foreach (var hit in _hits)
            {
                var c = hit.Client;
                bool active = c.Handle == _active;
                bool minimized = _minimized.Contains(c.Handle);
                DrawCaption(g, hit, active, minimized);

                if (minimized || hit.IsStage)
                {
                    using (var fill = new SolidBrush(Theme.Raised))
                        g.FillRectangle(fill, hit.IsStage ? hit.ClickArea : hit.Preview);
                }
                if (minimized)
                    TextRenderer.DrawText(g, "Minimized — click to restore", _font, hit.Preview, Theme.Gold, center);

                var border = hit.IsStage ? hit.ClickArea : hit.Preview;
                int w = active ? Math.Max(2, S(2)) : 1;
                using (var pen = new Pen(active ? Theme.Accent : Theme.Line, w))
                {
                    pen.Alignment = System.Drawing.Drawing2D.PenAlignment.Inset;
                    var outer = Rectangle.Inflate(border, w, w);
                    g.DrawRectangle(pen, outer.X, outer.Y, outer.Width - 1, outer.Height - 1);
                }
            }
        }

        private void DrawCaption(Graphics g, Hit hit, bool active, bool minimized)
        {
            var r = hit.Caption;
            if (r.Width <= 0 || r.Height <= 0)
                return;
            const TextFormatFlags flags = TextFormatFlags.VerticalCenter | TextFormatFlags.SingleLine | TextFormatFlags.NoPrefix | TextFormatFlags.EndEllipsis;
            var title = (hit.IsStage ? "Stage · " : string.Empty) + SlotTitle(hit.Client);
            var state = active ? "Active" : minimized ? "Minimized — click to restore" : "Click to activate";
            var stateColor = active ? Theme.Accent : minimized ? Theme.Gold : Theme.Muted;

            var stateSize = TextRenderer.MeasureText(g, state, _small, Size.Empty, TextFormatFlags.SingleLine | TextFormatFlags.NoPrefix);
            var titleSize = TextRenderer.MeasureText(g, title, _bold, Size.Empty, TextFormatFlags.SingleLine | TextFormatFlags.NoPrefix);
            bool roomForState = stateSize.Width + S(60) < r.Width;
            int titleRight = roomForState ? r.Right - stateSize.Width - S(8) : r.Right;
            var titleRect = Rectangle.FromLTRB(r.Left, r.Top, Math.Max(r.Left, titleRight), r.Bottom - S(3));
            TextRenderer.DrawText(g, title, _bold, titleRect, Theme.Text, flags | TextFormatFlags.Left);

            var hint = HotkeyHint(hit.Client);
            if (hint.Length > 0 && r.Left + titleSize.Width + S(8) < titleRight - S(30))
            {
                var hintRect = Rectangle.FromLTRB(r.Left + titleSize.Width + S(4), r.Top, titleRight, r.Bottom - S(3));
                TextRenderer.DrawText(g, hint, _small, hintRect, Theme.Muted, flags | TextFormatFlags.Left);
            }
            if (roomForState)
            {
                var stateRect = Rectangle.FromLTRB(titleRight, r.Top, r.Right, r.Bottom - S(3));
                TextRenderer.DrawText(g, state, _small, stateRect, stateColor, flags | TextFormatFlags.Right);
            }
        }

        private static string CornerText(PipCorner corner)
        {
            switch (corner)
            {
                case PipCorner.BottomLeft: return "bottom-left";
                case PipCorner.TopRight: return "top-right";
                case PipCorner.TopLeft: return "top-left";
                default: return "bottom-right";
            }
        }

        private Hit? HitAt(Point p, bool caption)
        {
            foreach (var h in _hits)
            {
                if (caption ? h.Caption.Contains(p) : h.ClickArea.Contains(p))
                    return h;
            }
            return null;
        }

        private void OnSurfaceClick(object? sender, MouseEventArgs e)
        {
            if (e.Button != MouseButtons.Left)
                return;
            var hit = HitAt(e.Location, false);
            if (hit != null)
                ActivateClient(_tracker.FindByHandle(hit.Client.Handle));
        }

        private void OnSurfaceDoubleClick(object? sender, MouseEventArgs e)
        {
            if (e.Button != MouseButtons.Left)
                return;
            var hit = HitAt(e.Location, true);
            if (hit != null && hit.Client.HasSlot)
                RenameSlot(hit.Client.Slot);
        }

        private void OnSurfaceMouseMove(object? sender, MouseEventArgs e)
        {
            var cursor = HitAt(e.Location, false) != null ? Cursors.Hand : Cursors.Default;
            if (_surface.Cursor != cursor)
                _surface.Cursor = cursor;
        }

        private void RenameSlot(int slot)
        {
            using (var dlg = new RenameDialog(slot, _settings.GetLabel(slot), DeviceDpi))
            {
                if (dlg.ShowDialog(this) != DialogResult.OK)
                    return;
                _settings.SetLabel(slot, dlg.SlotLabel);
            }
            SaveSettings();
            UpdateBmTargets();
            Relayout();
        }

        // ---------------------------------------------------------------- hotkeys

        private void RegisterHotkeys()
        {
            UnregisterHotkeys();
            var failed = new List<string>();
            foreach (var action in Hotkeys.AllActions)
            {
                if (!_settings.Hotkeys.TryGetValue(action, out var text) || string.IsNullOrEmpty(text))
                    continue;
                if (!Hotkeys.TryParse(text, out var hk))
                    continue;
                if (Native.RegisterHotKey(Handle, (int)action, (uint)hk.Modifiers | Native.MOD_NOREPEAT, (uint)hk.VirtualKey))
                    _registered.Add(action);
                else
                    failed.Add(Hotkeys.Format(hk));
            }
            _hotkeyProblem = failed.Count == 0
                ? string.Empty
                : (failed.Count == 1 ? "Hotkey " + failed[0] + " is" : "Hotkeys " + string.Join(", ", failed) + " are")
                  + " used by another program — change it in Settings.";
            UpdateStatus();
            _surface.Invalidate();
        }

        private void UnregisterHotkeys()
        {
            if (!IsHandleCreated)
            {
                _registered.Clear();
                return;
            }
            foreach (var action in _registered)
                Native.UnregisterHotKey(Handle, (int)action);
            _registered.Clear();
        }

        private void OnHotkey(HotkeyAction action)
        {
            switch (action)
            {
                case HotkeyAction.ShowMultiboxer:
                    ShowMultiboxer();
                    break;
                case HotkeyAction.NextClient:
                    CycleClient(1);
                    break;
                case HotkeyAction.PreviousClient:
                    CycleClient(-1);
                    break;
                default:
                    int slot = (int)action;
                    var c = _tracker.FindBySlot(slot);
                    if (c == null)
                        ShowTransient("No client in slot " + slot + ".");
                    else
                        ActivateClient(c);
                    break;
            }
        }

        // ---------------------------------------------------------------- settings & panel

        private void OpenSettings()
        {
            UnregisterHotkeys();
            try
            {
                using (var dlg = new SettingsDialog(_settings, DeviceDpi))
                {
                    if (dlg.ShowDialog(this) == DialogResult.OK)
                    {
                        _settings = dlg.Result;
                        SaveSettings();
                    }
                }
            }
            finally
            {
                RegisterHotkeys();
            }
            Relayout();
            ScheduleStagePlacement();
        }

        private void ToggleBmPanel()
        {
            _settings.BmPanelVisible = !_settings.BmPanelVisible;
            _bm.Visible = _settings.BmPanelVisible;
            UpdateBmButton();
            SaveSettings();
            Relayout();
        }

        private void UpdateBmButton()
        {
            _bmButton.Text = _settings.BmPanelVisible ? "Hide Black Market" : "Black Market";
            _bmButton.ForeColor = _settings.BmPanelVisible ? Theme.Accent : Theme.Text;
        }

        private void UpdateBmTargets()
        {
            var items = new List<KeyValuePair<int, string>>();
            foreach (var c in _tracker.Clients.Where(c => c.HasSlot))
                items.Add(new KeyValuePair<int, string>(c.Slot, SlotTitle(c)));
            int target = _settings.BmTargetSlot;
            if (target > 0 && items.All(i => i.Key != target))
            {
                var label = _settings.GetLabel(target);
                items.Add(new KeyValuePair<int, string>(target, target + " · " + (label.Length > 0 ? label : "Client") + " (not running)"));
                items.Sort((a, b) => a.Key.CompareTo(b.Key));
            }
            _bm.SetTargets(items, target);
        }

        private async void RefreshSiphoned()
        {
            if (_closing)
                return;
            if (_siphonedBusy)
            {
                _refreshAgain = true; // e.g. the post-start refresh landed during a slow port scan: run it afterwards
                return;
            }
            _siphonedBusy = true;
            _refreshAgain = false;
            _bm.ShowSnapshot(_snapshot, _siphoned.CanStart, true);
            SiphonedSnapshot result;
            try
            {
                result = await _siphoned.RefreshAsync();
            }
            catch (Exception ex) when (!(ex is OutOfMemoryException))
            {
                result = new SiphonedSnapshot(SiphonedState.Error, null, null, Array.Empty<BmOpportunity>(), DateTime.UtcNow, "Siphoned request failed: " + ex.Message);
            }
            finally
            {
                _siphonedBusy = false;
            }
            if (_closing || IsDisposed)
                return;
            _snapshot = result;
            _bm.ShowSnapshot(_snapshot, _siphoned.CanStart, false);
            UpdateStatus();
            if (_bmTimer.Interval != RefreshMs && (result.State == SiphonedState.Ready || DateTime.UtcNow > _fastRefreshUntil))
                _bmTimer.Interval = RefreshMs;
            if (_refreshAgain)
                RefreshSiphoned();
        }

        private void StartSiphoned()
        {
            try
            {
                _siphoned.StartSiphoned();
                ShowTransient("Starting Siphoned…");
                // Siphoned needs a few seconds to come up: check every few seconds until it answers (at most a minute).
                _fastRefreshUntil = DateTime.UtcNow.AddSeconds(60);
                _bmTimer.Interval = StartingRefreshMs;
            }
            catch (Exception ex) when (ex is Win32Exception || ex is FileNotFoundException || ex is InvalidOperationException)
            {
                ShowTransient("Could not start Siphoned: " + ex.Message);
            }
        }

        private void OnBmRowClicked(object? sender, BmOpportunity row)
        {
            if (!TryCopy(row.Name))
            {
                ShowTransient("Could not copy to the clipboard — another program is using it. Try again.");
                return;
            }
            var target = _settings.BmTargetSlot > 0 ? _tracker.FindBySlot(_settings.BmTargetSlot) : ActiveClient;
            ActivateClient(target);
            ShowTransient("Copied \"" + row.Name + "\". Paste it into the market search with Ctrl+V.");
        }

        private static bool TryCopy(string text)
        {
            // Clipboard.SetText alone retries 10 × 100 ms (twice: set + flush) on the UI thread when another program
            // holds the clipboard; keep the wait short so the multiboxer never freezes for seconds.
            try
            {
                Clipboard.SetDataObject(new DataObject(DataFormats.UnicodeText, text), true, 4, 50);
                return true;
            }
            catch (ExternalException)
            {
                return false;
            }
        }

        // ---------------------------------------------------------------- status

        private void ShowTransient(string message)
        {
            _transient = message;
            _transientTimer.Stop();
            _transientTimer.Start();
            UpdateStatus();
        }

        private void UpdateStatus()
        {
            string text;
            if (_transient.Length > 0)
            {
                text = _transient;
            }
            else
            {
                var parts = new List<string>();
                if (_hotkeyProblem.Length > 0) parts.Add(_hotkeyProblem);
                if (!string.IsNullOrEmpty(_loadProblem)) parts.Add(_loadProblem!);
                parts.Add(_snapshot?.Message ?? "Looking for Siphoned…");
                text = string.Join("  ·  ", parts);
            }
            _statusLabel.Text = text;
            _statusLabel.ForeColor = _hotkeyProblem.Length > 0 && _transient.Length == 0 ? Theme.Gold : Theme.Text;
        }

        private sealed class StageCorrection
        {
            public StageCorrection(IntPtr handle, Rectangle stage, bool fit)
            {
                Handle = handle;
                Stage = stage;
                Fit = fit;
            }

            public IntPtr Handle { get; }
            public Rectangle Stage { get; }
            public bool Fit { get; }
        }

        private sealed class Hit
        {
            public Hit(AlbionClient client, Rectangle caption, Rectangle preview, Rectangle clickArea, bool isStage)
            {
                Client = client;
                Caption = caption;
                Preview = preview;
                ClickArea = clickArea;
                IsStage = isStage;
            }

            public AlbionClient Client { get; }
            public Rectangle Caption { get; }
            public Rectangle Preview { get; }
            public Rectangle ClickArea { get; }
            public bool IsStage { get; }
        }

        /// <summary>The preview area. DWM draws thumbnails over it; it paints captions, borders and messages.</summary>
        private sealed class PreviewSurface : Control
        {
            public PreviewSurface()
            {
                SetStyle(ControlStyles.AllPaintingInWmPaint | ControlStyles.OptimizedDoubleBuffer | ControlStyles.UserPaint
                    | ControlStyles.ResizeRedraw | ControlStyles.StandardClick | ControlStyles.StandardDoubleClick, true);
            }
        }
    }
}
