using System;
using System.Drawing;
using System.Windows.Forms;

namespace AlbionMultiboxer
{
    /// <summary>Siphoned dark theme.</summary>
    internal static class Theme
    {
        public static readonly Color Background = ColorTranslator.FromHtml("#0c141b");
        public static readonly Color Panel = ColorTranslator.FromHtml("#14212a");
        public static readonly Color Raised = ColorTranslator.FromHtml("#101b22");
        public static readonly Color Text = ColorTranslator.FromHtml("#eaf4f5");
        public static readonly Color Muted = ColorTranslator.FromHtml("#9bb1ba");
        public static readonly Color Line = ColorTranslator.FromHtml("#30414c");
        public static readonly Color Accent = ColorTranslator.FromHtml("#7ce1be");
        public static readonly Color Gold = ColorTranslator.FromHtml("#e5bf73");
        public static readonly Color Red = ColorTranslator.FromHtml("#f0a5a0");

        public const string FontFamily = "Segoe UI";

        /// <summary>Pixel-unit font so its size follows the window's DPI, not the system DPI.</summary>
        public static Font Font(float pixelsAt96, int dpi, FontStyle style = FontStyle.Regular)
        {
            return new Font(FontFamily, pixelsAt96 * dpi / 96f, style, GraphicsUnit.Pixel);
        }

        public static int Scale(int valueAt96, int dpi) => (int)Math.Round(valueAt96 * dpi / 96.0);

        public static void StyleButton(Button b)
        {
            b.FlatStyle = FlatStyle.Flat;
            b.FlatAppearance.BorderColor = Line;
            b.FlatAppearance.MouseOverBackColor = Panel;
            b.FlatAppearance.MouseDownBackColor = Background;
            b.BackColor = Raised;
            b.ForeColor = Text;
            b.UseVisualStyleBackColor = false;
            b.Cursor = Cursors.Hand;
        }

        public static void StyleCombo(ComboBox c)
        {
            c.FlatStyle = FlatStyle.Flat;
            c.BackColor = Raised;
            c.ForeColor = Text;
            c.DropDownStyle = ComboBoxStyle.DropDownList;
        }

        public static void StyleInput(Control c)
        {
            c.BackColor = Raised;
            c.ForeColor = Text;
        }
    }
}
