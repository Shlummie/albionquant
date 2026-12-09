using System;
using System.Collections.Generic;
using System.Drawing;
using System.Windows.Forms;

namespace AlbionMultiboxer
{
    /// <summary>Black Market opportunities from Siphoned. Clicking a row copies the item name; it never pastes or types.</summary>
    internal sealed class BmPanel : Panel
    {
        public const int WidthAt96 = 360;

        private readonly TableLayoutPanel _table;
        private readonly Label _title;
        private readonly Button _refresh;
        private readonly Label _updated;
        private readonly Label _targetLabel;
        private readonly ComboBox _target;
        private readonly Label _message;
        private readonly Button _start;
        private readonly ListBox _list;
        private readonly Label _footer;
        private readonly List<int> _targetSlots = new List<int>();
        private readonly Timer _ageTimer;
        private Font _font;
        private Font _bold;
        private Font _small;
        private Font _titleFont;
        private int _dpi = 96;
        private int _fontDpi; // DPI the fonts were built for; 0 = constructor placeholders
        private bool _updatingTargets;
        private SiphonedSnapshot? _snapshot;

        public BmPanel()
        {
            BackColor = Theme.Panel;
            ForeColor = Theme.Text;
            DoubleBuffered = true;
            _font = Theme.Font(13, 96);
            _bold = Theme.Font(13, 96, FontStyle.Bold);
            _small = Theme.Font(12, 96);
            _titleFont = Theme.Font(16, 96, FontStyle.Bold);

            _table = new TableLayoutPanel { Dock = DockStyle.Fill, ColumnCount = 2, RowCount = 6, BackColor = Theme.Panel };
            _table.ColumnStyles.Add(new ColumnStyle(SizeType.Percent, 100));
            _table.ColumnStyles.Add(new ColumnStyle(SizeType.AutoSize));
            for (int i = 0; i < 4; i++)
                _table.RowStyles.Add(new RowStyle(SizeType.AutoSize));
            _table.RowStyles.Add(new RowStyle(SizeType.Percent, 100));
            _table.RowStyles.Add(new RowStyle(SizeType.AutoSize));

            _title = new Label { Text = "Black Market", AutoSize = true, ForeColor = Theme.Text, Anchor = AnchorStyles.Left };
            _refresh = new Button { Text = "Refresh", AutoSize = true, Anchor = AnchorStyles.Right };
            Theme.StyleButton(_refresh);
            _refresh.Click += (s, e) => RefreshRequested?.Invoke(this, EventArgs.Empty);
            _table.Controls.Add(_title, 0, 0);
            _table.Controls.Add(_refresh, 1, 0);

            _updated = new Label { Text = string.Empty, AutoSize = true, ForeColor = Theme.Muted };
            _table.Controls.Add(_updated, 0, 1);
            _table.SetColumnSpan(_updated, 2);

            var targetRow = new FlowLayoutPanel { AutoSize = true, AutoSizeMode = AutoSizeMode.GrowAndShrink, WrapContents = false, BackColor = Theme.Panel, Dock = DockStyle.Fill };
            _targetLabel = new Label { Text = "Paste into:", AutoSize = true, ForeColor = Theme.Muted, Anchor = AnchorStyles.Left };
            _target = new ComboBox();
            Theme.StyleCombo(_target);
            _target.SelectedIndexChanged += OnTargetChanged;
            targetRow.Controls.Add(_targetLabel);
            targetRow.Controls.Add(_target);
            _table.Controls.Add(targetRow, 0, 2);
            _table.SetColumnSpan(targetRow, 2);

            var messageRow = new FlowLayoutPanel { AutoSize = true, AutoSizeMode = AutoSizeMode.GrowAndShrink, FlowDirection = FlowDirection.TopDown, WrapContents = false, BackColor = Theme.Panel, Dock = DockStyle.Fill };
            _message = new Label { AutoSize = true, ForeColor = Theme.Text };
            _start = new Button { Text = "Start Siphoned", AutoSize = true, Visible = false };
            Theme.StyleButton(_start);
            _start.ForeColor = Theme.Accent;
            _start.Click += (s, e) => StartSiphonedRequested?.Invoke(this, EventArgs.Empty);
            messageRow.Controls.Add(_message);
            messageRow.Controls.Add(_start);
            _table.Controls.Add(messageRow, 0, 3);
            _table.SetColumnSpan(messageRow, 2);

            _list = new ListBox
            {
                Dock = DockStyle.Fill,
                DrawMode = DrawMode.OwnerDrawFixed,
                BorderStyle = BorderStyle.None,
                BackColor = Theme.Panel,
                ForeColor = Theme.Text,
                IntegralHeight = false,
                Cursor = Cursors.Hand,
            };
            _list.DrawItem += OnDrawItem;
            _list.MouseClick += OnListClick;
            _table.Controls.Add(_list, 0, 4);
            _table.SetColumnSpan(_list, 2);

            _footer = new Label
            {
                Text = "Estimates from public prices. Check quantity and quality in game.",
                AutoSize = true,
                ForeColor = Theme.Muted,
            };
            _table.Controls.Add(_footer, 0, 5);
            _table.SetColumnSpan(_footer, 2);

            Controls.Add(_table);

            _ageTimer = new Timer { Interval = 15000 };
            _ageTimer.Tick += (s, e) => UpdateAge();
            _ageTimer.Start();

            ApplyDpi(96);
            ShowSnapshot(null, false, true);
        }

        public event EventHandler? RefreshRequested;
        public event EventHandler? StartSiphonedRequested;
        public event EventHandler<BmOpportunity>? RowClicked;
        public event EventHandler<int>? TargetChanged;

        public void ApplyDpi(int dpi)
        {
            _dpi = dpi;
            if (dpi != _fontDpi)
            {
                // New fonts first, assigned everywhere, then dispose the old ones (never leave a control on a disposed font).
                var old = new[] { _font, _bold, _small, _titleFont };
                _font = Theme.Font(13, dpi);
                _bold = Theme.Font(13, dpi, FontStyle.Bold);
                _small = Theme.Font(12, dpi);
                _titleFont = Theme.Font(16, dpi, FontStyle.Bold);
                Font = _font;
                _title.Font = _titleFont;
                _updated.Font = _small;
                _footer.Font = _small;
                _targetLabel.Font = _font;
                _target.Font = _font;
                _message.Font = _font;
                _list.Font = _font;
                _fontDpi = dpi;
                foreach (var f in old)
                    f.Dispose();
            }
            _target.Width = S(200);
            _list.ItemHeight = Math.Min(255, S(68)); // three lines: item + profit, buy cap, prices + age
            Padding = new Padding(S(12), S(10), S(12), S(10));
            int textWidth = Math.Max(S(120), Width - Padding.Horizontal - S(8));
            _message.MaximumSize = new Size(textWidth, 0);
            _footer.MaximumSize = new Size(textWidth, 0);
            _list.Invalidate();
        }

        protected override void OnResize(EventArgs eventargs)
        {
            base.OnResize(eventargs);
            int textWidth = Math.Max(S(120), Width - Padding.Horizontal - S(8));
            _message.MaximumSize = new Size(textWidth, 0);
            _footer.MaximumSize = new Size(textWidth, 0);
            _list.Invalidate();
        }

        /// <summary>Shows Siphoned's state. <paramref name="snapshot"/> null = first load in progress.</summary>
        public void ShowSnapshot(SiphonedSnapshot? snapshot, bool canStart, bool busy)
        {
            _snapshot = snapshot;
            _refresh.Enabled = !busy;
            var name = snapshot?.ServerName ?? string.Empty;
            _title.Text = name.Length > 0 ? "Black Market · " + name : "Black Market";

            string message;
            bool showStart = false;
            IReadOnlyList<BmOpportunity> rows = Array.Empty<BmOpportunity>();
            if (snapshot == null)
            {
                message = busy ? "Looking for Siphoned…" : SiphonedClient.NotRunningMessage;
            }
            else if (snapshot.State == SiphonedState.NotRunning)
            {
                message = SiphonedClient.NotRunningMessage;
                showStart = canStart;
            }
            else if (snapshot.State == SiphonedState.Error)
            {
                message = snapshot.Message;
            }
            else if (snapshot.Opportunities.Count == 0)
            {
                message = "No Black Market trades pass your filters right now.";
            }
            else
            {
                message = string.Empty;
                rows = snapshot.Opportunities;
            }

            _message.Text = message;
            _message.Visible = message.Length > 0;
            _start.Visible = showStart;

            int top = _list.Items.Count > 0 ? _list.TopIndex : 0;
            _list.BeginUpdate();
            _list.Items.Clear();
            foreach (var r in rows)
                _list.Items.Add(r);
            _list.EndUpdate();
            if (_list.Items.Count > 0)
                _list.TopIndex = Math.Min(top, _list.Items.Count - 1);
            _list.Visible = rows.Count > 0;
            UpdateAge();
        }

        /// <summary>Target picker: slot 0 = last active client, then the given slots.</summary>
        public void SetTargets(IReadOnlyList<KeyValuePair<int, string>> slots, int selectedSlot)
        {
            _updatingTargets = true;
            try
            {
                _target.BeginUpdate();
                _target.Items.Clear();
                _targetSlots.Clear();
                _target.Items.Add("Last active client");
                _targetSlots.Add(0);
                foreach (var kv in slots)
                {
                    _target.Items.Add(kv.Value);
                    _targetSlots.Add(kv.Key);
                }
                _target.EndUpdate();
                int index = _targetSlots.IndexOf(selectedSlot);
                _target.SelectedIndex = index >= 0 ? index : 0;
            }
            finally
            {
                _updatingTargets = false;
            }
        }

        private void OnTargetChanged(object? sender, EventArgs e)
        {
            if (_updatingTargets || _target.SelectedIndex < 0 || _target.SelectedIndex >= _targetSlots.Count)
                return;
            TargetChanged?.Invoke(this, _targetSlots[_target.SelectedIndex]);
        }

        private void UpdateAge()
        {
            if (_snapshot == null || _snapshot.State != SiphonedState.Ready)
            {
                _updated.Text = _snapshot == null ? string.Empty : Formatting.Checked(_snapshot.FetchedUtc);
                return;
            }
            _updated.Text = Formatting.Updated(DateTime.UtcNow - _snapshot.FetchedUtc);
        }

        private void OnListClick(object? sender, MouseEventArgs e)
        {
            if (e.Button != MouseButtons.Left)
                return;
            int index = _list.IndexFromPoint(e.Location);
            // LB_ITEMFROMPOINT returns the nearest row, so a click in the empty space below the list would copy the last row.
            if (index >= 0 && index < _list.Items.Count && _list.GetItemRectangle(index).Contains(e.Location)
                && _list.Items[index] is BmOpportunity row)
                RowClicked?.Invoke(this, row);
        }

        private void OnDrawItem(object? sender, DrawItemEventArgs e)
        {
            var g = e.Graphics;
            var b = e.Bounds;
            bool selected = (e.State & DrawItemState.Selected) != 0;
            using (var bg = new SolidBrush(selected ? Theme.Raised : Theme.Panel))
                g.FillRectangle(bg, b);
            using (var pen = new Pen(Theme.Line))
                g.DrawLine(pen, b.Left, b.Bottom - 1, b.Right, b.Bottom - 1);
            if (e.Index < 0 || e.Index >= _list.Items.Count || !(_list.Items[e.Index] is BmOpportunity row))
                return;

            int pad = S(6);
            int gap = S(6);
            int lineH = (b.Height - 2 * pad) / 3;
            var line1 = new Rectangle(b.Left + pad, b.Top + pad, Math.Max(0, b.Width - 2 * pad), lineH);
            var line2 = new Rectangle(line1.Left, line1.Bottom, line1.Width, lineH);
            var line3 = new Rectangle(line1.Left, line2.Bottom, line1.Width, lineH);
            const TextFormatFlags flags = TextFormatFlags.VerticalCenter | TextFormatFlags.EndEllipsis | TextFormatFlags.NoPrefix | TextFormatFlags.SingleLine;

            // Line 1: the item, and the estimated profit on the right.
            var profitColor = row.NetProfit.HasValue && row.NetProfit.Value < 0 ? Theme.Red : Theme.Accent;
            int profitW = row.ProfitText.Length > 0 ? TextRenderer.MeasureText(g, row.ProfitText, _bold, Size.Empty, flags).Width : 0;
            TextRenderer.DrawText(g, row.ProfitText, _bold, line1, profitColor, flags | TextFormatFlags.Right);
            TextRenderer.DrawText(g, row.Title, _bold, LeftPart(line1, line1.Right - profitW - gap), Theme.Text, flags | TextFormatFlags.Left);

            // Line 2: what to do ("Buy at most 125,000 in Martlock"), with the Estimate tag on the right.
            int buyRight = line2.Right;
            if (row.Estimated)
            {
                var tagSize = TextRenderer.MeasureText(g, "Estimate", _small, Size.Empty, TextFormatFlags.NoPadding);
                int tagW = tagSize.Width + S(8);
                var tag = new Rectangle(line2.Right - tagW - 1, line2.Top + (line2.Height - tagSize.Height - S(2)) / 2, tagW, tagSize.Height + S(2));
                using (var pen = new Pen(Theme.Gold))
                    g.DrawRectangle(pen, tag);
                TextRenderer.DrawText(g, "Estimate", _small, tag, Theme.Gold, TextFormatFlags.HorizontalCenter | TextFormatFlags.VerticalCenter | TextFormatFlags.NoPadding);
                buyRight = tag.Left - gap;
            }
            TextRenderer.DrawText(g, row.BuyLine, _small, LeftPart(line2, buyRight), Theme.Text, flags | TextFormatFlags.Left);

            // Line 3: the prices behind it, and the age of the older price on the right.
            var age = row.OlderAgeSeconds.HasValue ? Formatting.Age(row.OlderAgeSeconds.Value) + " old" : string.Empty;
            int ageW = age.Length > 0 ? TextRenderer.MeasureText(g, age, _small, Size.Empty, flags).Width : 0;
            if (age.Length > 0)
                TextRenderer.DrawText(g, age, _small, line3, Theme.Muted, flags | TextFormatFlags.Right);
            TextRenderer.DrawText(g, row.PriceLine, _small, LeftPart(line3, line3.Right - ageW - gap), Theme.Muted, flags | TextFormatFlags.Left);
        }

        private static Rectangle LeftPart(Rectangle line, int right) => Rectangle.FromLTRB(line.Left, line.Top, Math.Max(line.Left, right), line.Bottom);

        private int S(int v) => Theme.Scale(v, _dpi);

        protected override void Dispose(bool disposing)
        {
            if (disposing)
            {
                _ageTimer.Dispose();
                _font.Dispose();
                _bold.Dispose();
                _small.Dispose();
                _titleFont.Dispose();
            }
            base.Dispose(disposing);
        }
    }
}
