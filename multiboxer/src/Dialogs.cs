using System;
using System.Collections.Generic;
using System.Drawing;
using System.Windows.Forms;

namespace AlbionMultiboxer
{
    /// <summary>Base for small dark dialogs laid out top to bottom.</summary>
    internal abstract class DarkDialog : Form
    {
        protected readonly int Dpi;
        protected readonly Font BodyFont;
        protected readonly TableLayoutPanel Table;

        protected DarkDialog(string title, int dpi)
        {
            Dpi = dpi;
            Text = title;
            FormBorderStyle = FormBorderStyle.FixedDialog;
            MaximizeBox = false;
            MinimizeBox = false;
            ShowInTaskbar = false;
            StartPosition = FormStartPosition.CenterParent;
            AutoScaleMode = AutoScaleMode.None;
            BackColor = Theme.Background;
            ForeColor = Theme.Text;
            BodyFont = Theme.Font(14, dpi);
            Font = BodyFont;
            AutoSize = true;
            AutoSizeMode = AutoSizeMode.GrowAndShrink;
            Padding = Padding.Empty;

            Table = new TableLayoutPanel
            {
                ColumnCount = 2,
                AutoSize = true,
                AutoSizeMode = AutoSizeMode.GrowAndShrink,
                Location = new Point(S(14), S(14)),
                Margin = new Padding(S(14)),
                BackColor = Theme.Background,
            };
            Table.ColumnStyles.Add(new ColumnStyle(SizeType.AutoSize));
            Table.ColumnStyles.Add(new ColumnStyle(SizeType.AutoSize));
            Controls.Add(Table);
        }

        protected int S(int v) => Theme.Scale(v, Dpi);

        protected Label AddLabel(string text, int column, int row, Color? color = null)
        {
            var l = new Label
            {
                Text = text,
                AutoSize = true,
                ForeColor = color ?? Theme.Text,
                Anchor = AnchorStyles.Left,
                Margin = new Padding(S(3), S(5), S(10), S(5)),
            };
            Table.Controls.Add(l, column, row);
            return l;
        }

        protected void AddButtons(int row, Func<bool> onOk)
        {
            var flow = new FlowLayoutPanel
            {
                FlowDirection = FlowDirection.RightToLeft,
                AutoSize = true,
                AutoSizeMode = AutoSizeMode.GrowAndShrink,
                Dock = DockStyle.Fill,
                Margin = new Padding(0, S(12), 0, 0),
                BackColor = Theme.Background,
            };
            var cancel = new Button { Text = "Cancel", DialogResult = DialogResult.Cancel, AutoSize = true, Padding = new Padding(S(8), S(2), S(8), S(2)) };
            var ok = new Button { Text = "Save", AutoSize = true, Padding = new Padding(S(8), S(2), S(8), S(2)) };
            Theme.StyleButton(cancel);
            Theme.StyleButton(ok);
            ok.ForeColor = Theme.Accent;
            ok.Click += (s, e) =>
            {
                if (onOk())
                {
                    DialogResult = DialogResult.OK;
                    Close();
                }
            };
            flow.Controls.Add(cancel);
            flow.Controls.Add(ok);
            Table.Controls.Add(flow, 0, row);
            Table.SetColumnSpan(flow, 2);
            AcceptButton = ok;
            CancelButton = cancel;
        }

        protected override void Dispose(bool disposing)
        {
            if (disposing)
                BodyFont.Dispose();
            base.Dispose(disposing);
        }
    }

    /// <summary>Asks for a slot label.</summary>
    internal sealed class RenameDialog : DarkDialog
    {
        private readonly TextBox _box;

        public RenameDialog(int slot, string current, int dpi)
            : base("Rename client " + slot, dpi)
        {
            AddLabel("Label for client " + slot + ":", 0, 0);
            _box = new TextBox { Text = current, Width = S(220), MaxLength = MultiboxerSettings.MaxLabelLength, BorderStyle = BorderStyle.FixedSingle };
            Theme.StyleInput(_box);
            Table.Controls.Add(_box, 1, 0);
            var hint = AddLabel("Leave empty to remove the label.", 0, 1, Theme.Muted);
            Table.SetColumnSpan(hint, 2);
            AddButtons(2, () => true);
        }

        public string SlotLabel => MultiboxerSettings.CleanLabel(_box.Text);
    }

    /// <summary>Hotkeys, Stage fit and picture-in-picture options. Edits a copy of the settings.</summary>
    internal sealed class SettingsDialog : DarkDialog
    {
        private readonly MultiboxerSettings _settings;
        private readonly Dictionary<HotkeyAction, HotkeyBox> _boxes = new Dictionary<HotkeyAction, HotkeyBox>();
        private readonly CheckBox _stageFit;
        private readonly ComboBox _corner;
        private readonly NumericUpDown _width;
        private readonly NumericUpDown _opacity;
        private readonly Label _error;

        private static readonly PipCorner[] Corners = { PipCorner.BottomRight, PipCorner.BottomLeft, PipCorner.TopRight, PipCorner.TopLeft };
        private static readonly string[] CornerNames = { "Bottom right", "Bottom left", "Top right", "Top left" };

        public SettingsDialog(MultiboxerSettings current, int dpi)
            : base("Multiboxer settings", dpi)
        {
            _settings = current.Clone();
            int row = 0;

            var head = AddLabel("Hotkeys (click a box, press the keys; Backspace clears)", 0, row++, Theme.Muted);
            Table.SetColumnSpan(head, 2);
            foreach (var action in Hotkeys.AllActions)
            {
                AddLabel(Hotkeys.DisplayName(action), 0, row);
                var box = new HotkeyBox(_settings.Hotkeys.TryGetValue(action, out var hk) ? hk : string.Empty) { Width = S(200) };
                Theme.StyleInput(box);
                _boxes[action] = box;
                Table.Controls.Add(box, 1, row++);
            }

            _stageFit = new CheckBox
            {
                Text = "Stage layout: resize the active client to fit the stage",
                Checked = _settings.StageFit,
                AutoSize = true,
                ForeColor = Theme.Text,
                Margin = new Padding(S(3), S(12), S(3), S(5)),
            };
            Table.Controls.Add(_stageFit, 0, row);
            Table.SetColumnSpan(_stageFit, 2);
            row++;

            AddLabel("Picture-in-picture corner", 0, row);
            _corner = new ComboBox { Width = S(200) };
            Theme.StyleCombo(_corner);
            _corner.Items.AddRange(CornerNames);
            _corner.SelectedIndex = Math.Max(0, Array.IndexOf(Corners, _settings.PipCorner));
            Table.Controls.Add(_corner, 1, row++);

            AddLabel("Picture-in-picture width (px)", 0, row);
            _width = new NumericUpDown
            {
                Minimum = MultiboxerSettings.MinPipWidth,
                Maximum = MultiboxerSettings.MaxPipWidth,
                Increment = 20,
                Value = _settings.PipWidth,
                Width = S(100),
            };
            Theme.StyleInput(_width);
            Table.Controls.Add(_width, 1, row++);

            AddLabel("Picture-in-picture opacity (%)", 0, row);
            _opacity = new NumericUpDown
            {
                Minimum = (decimal)(MultiboxerSettings.MinPipOpacity * 100),
                Maximum = (decimal)(MultiboxerSettings.MaxPipOpacity * 100),
                Increment = 5,
                Value = (decimal)Math.Round(_settings.PipOpacity * 100),
                Width = S(100),
            };
            Theme.StyleInput(_opacity);
            Table.Controls.Add(_opacity, 1, row++);

            _error = AddLabel(string.Empty, 0, row++, Theme.Red);
            Table.SetColumnSpan(_error, 2);
            AddButtons(row, TryCommit);
        }

        /// <summary>The edited settings (valid after OK).</summary>
        public MultiboxerSettings Result => _settings;

        private bool TryCommit()
        {
            var seen = new Dictionary<string, HotkeyAction>(StringComparer.OrdinalIgnoreCase);
            foreach (var kv in _boxes)
            {
                var text = kv.Value.Text.Trim();
                if (text.Length == 0)
                {
                    _settings.Hotkeys[kv.Key] = string.Empty;
                    continue;
                }
                var norm = Hotkeys.Normalize(text);
                if (norm == null)
                {
                    _error.Text = Hotkeys.DisplayName(kv.Key) + ": \"" + text + "\" is not a valid hotkey.";
                    return false;
                }
                if (seen.TryGetValue(norm, out var other))
                {
                    _error.Text = norm + " is used for both " + Hotkeys.DisplayName(other) + " and " + Hotkeys.DisplayName(kv.Key) + ".";
                    return false;
                }
                seen[norm] = kv.Key;
                _settings.Hotkeys[kv.Key] = norm;
            }
            _settings.StageFit = _stageFit.Checked;
            _settings.PipCorner = Corners[Math.Max(0, _corner.SelectedIndex)];
            _settings.PipWidth = (int)_width.Value;
            _settings.PipOpacity = (double)_opacity.Value / 100.0;
            _settings.Clamp();
            return true;
        }
    }

    /// <summary>Text box that records a key combination instead of text.</summary>
    internal sealed class HotkeyBox : TextBox
    {
        public HotkeyBox(string initial)
        {
            Text = initial;
            ReadOnly = true;
            BorderStyle = BorderStyle.FixedSingle;
            ShortcutsEnabled = false;
            Cursor = Cursors.Hand;
        }

        // Every key combination is recorded, except the plain dialog keys (none of them can be a hotkey): Tab and
        // Shift+Tab move focus, Enter saves, Esc cancels. Swallowing them trapped keyboard users in the first box.
        protected override bool IsInputKey(Keys keyData)
        {
            switch (keyData)
            {
                case Keys.Tab:
                case Keys.Tab | Keys.Shift:
                case Keys.Enter:
                case Keys.Escape:
                    return false;
                default:
                    return true;
            }
        }

        protected override void OnKeyDown(KeyEventArgs e)
        {
            e.Handled = true;
            e.SuppressKeyPress = true;
            var key = e.KeyCode;
            if ((key == Keys.Back || key == Keys.Delete) && e.Modifiers == Keys.None)
            {
                Text = string.Empty;
                return;
            }
            var mods = HotkeyModifiers.None;
            if (e.Control) mods |= HotkeyModifiers.Ctrl;
            if (e.Alt) mods |= HotkeyModifiers.Alt;
            if (e.Shift) mods |= HotkeyModifiers.Shift;
            if (mods == HotkeyModifiers.None || Hotkeys.KeyName((int)key) == null)
                return;
            Text = Hotkeys.Format(new Hotkey(mods, (int)key));
        }

        protected override bool ProcessCmdKey(ref Message msg, Keys keyData)
        {
            // Let Alt+key reach OnKeyDown instead of the dialog's mnemonic handling.
            if ((keyData & Keys.Alt) == Keys.Alt)
            {
                OnKeyDown(new KeyEventArgs(keyData));
                return true;
            }
            return base.ProcessCmdKey(ref msg, keyData);
        }
    }
}
