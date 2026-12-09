using System;
using System.Collections.Generic;
using System.Drawing;

namespace AlbionMultiboxer
{
    public enum LayoutKind
    {
        Grid,
        Stage,
        Pip,
    }

    public enum PipCorner
    {
        BottomRight,
        BottomLeft,
        TopRight,
        TopLeft,
    }

    /// <summary>One preview: its whole cell, the caption row above the preview, and the preview itself.</summary>
    public readonly struct PreviewCell
    {
        public PreviewCell(Rectangle cell, Rectangle caption, Rectangle preview)
        {
            Cell = cell;
            Caption = caption;
            Preview = preview;
        }

        public Rectangle Cell { get; }
        public Rectangle Caption { get; }
        public Rectangle Preview { get; }
    }

    public sealed class GridResult
    {
        public GridResult(int columns, int rows, IReadOnlyList<PreviewCell> cells)
        {
            Columns = columns;
            Rows = rows;
            Cells = cells;
        }

        public int Columns { get; }
        public int Rows { get; }

        /// <summary>One entry per source, same order.</summary>
        public IReadOnlyList<PreviewCell> Cells { get; }
    }

    public sealed class StageResult
    {
        public StageResult(Rectangle stageCaption, Rectangle stageRect, Rectangle stagePreview, Rectangle strip, bool stripOnRight, GridResult stripGrid)
        {
            StageCaption = stageCaption;
            StageRect = stageRect;
            StagePreview = stagePreview;
            Strip = strip;
            StripOnRight = stripOnRight;
            StripGrid = stripGrid;
        }

        public Rectangle StageCaption { get; }

        /// <summary>Where the active client's visible frame is placed.</summary>
        public Rectangle StageRect { get; }

        /// <summary>The active client's thumbnail inside <see cref="StageRect"/>, aspect kept.</summary>
        public Rectangle StagePreview { get; }

        /// <summary>Empty when there are no other clients.</summary>
        public Rectangle Strip { get; }

        public bool StripOnRight { get; }
        public GridResult StripGrid { get; }
    }

    /// <summary>Pure layout math in physical pixels. No WinForms, no P/Invoke.</summary>
    public static class Layout
    {
        public static readonly Size DefaultSource = new Size(16, 9);
        public const double StripFraction = 0.22;
        public const double WideAspect = 1.6;
        public const int PipGap = 8;

        public static Size Normalize(Size source) => source.Width > 0 && source.Height > 0 ? source : DefaultSource;

        /// <summary>Largest rectangle with the source's aspect ratio, centred in <paramref name="box"/>.</summary>
        public static Rectangle Fit(Rectangle box, Size source)
        {
            if (box.Width <= 0 || box.Height <= 0)
                return new Rectangle(box.X, box.Y, 0, 0);
            var s = Normalize(source);
            double scale = Math.Min((double)box.Width / s.Width, (double)box.Height / s.Height);
            int w = Math.Max(1, Math.Min(box.Width, (int)Math.Round(s.Width * scale)));
            int h = Math.Max(1, Math.Min(box.Height, (int)Math.Round(s.Height * scale)));
            return new Rectangle(box.X + (box.Width - w) / 2, box.Y + (box.Height - h) / 2, w, h);
        }

        /// <summary>
        /// Columns × rows that maximise total preview area for the sources. Each cell reserves a caption row;
        /// each preview keeps its source's aspect ratio. A partly filled last row is centred.
        /// </summary>
        public static GridResult Grid(Rectangle area, IReadOnlyList<Size> sources, int captionHeight, int gap)
        {
            int n = sources.Count;
            if (n == 0)
                return new GridResult(0, 0, Array.Empty<PreviewCell>());

            int bestCols = 1;
            double bestScore = -1;
            for (int cols = 1; cols <= n; cols++)
            {
                int rows = (n + cols - 1) / cols;
                if ((cols - 1) * rows >= n)
                    continue; // same row count with fewer columns already covers it
                var cell = CellSize(area, cols, rows, gap);
                var box = new Size(cell.Width, cell.Height - captionHeight);
                double score = 0;
                if (box.Width > 0 && box.Height > 0)
                {
                    foreach (var src in sources)
                    {
                        var fit = Fit(new Rectangle(Point.Empty, box), src);
                        score += (double)fit.Width * fit.Height;
                    }
                }
                if (score > bestScore)
                {
                    bestScore = score;
                    bestCols = cols;
                }
            }

            int bestRows = (n + bestCols - 1) / bestCols;
            var size = CellSize(area, bestCols, bestRows, gap);
            var cells = new PreviewCell[n];
            for (int i = 0; i < n; i++)
            {
                int row = i / bestCols;
                int col = i % bestCols;
                int inRow = row == bestRows - 1 ? n - row * bestCols : bestCols;
                int rowWidth = inRow * size.Width + (inRow - 1) * gap;
                int rowX = area.X + (area.Width - rowWidth) / 2;
                var cell = new Rectangle(rowX + col * (size.Width + gap), area.Y + row * (size.Height + gap), size.Width, size.Height);
                cells[i] = MakeCell(cell, sources[i], captionHeight);
            }
            return new GridResult(bestCols, bestRows, cells);
        }

        /// <summary>
        /// A stage for the active client plus a strip with the others: the strip goes on the right when the
        /// area is wide (width/height &gt; 1.6), else at the bottom, and takes about 22 % of the area.
        /// </summary>
        public static StageResult Stage(Rectangle area, Size stageSource, IReadOnlyList<Size> others, int captionHeight, int gap)
        {
            Rectangle stageArea = area;
            Rectangle strip = Rectangle.Empty;
            bool onRight = area.Height > 0 && (double)area.Width / area.Height > WideAspect;
            if (others.Count > 0)
            {
                if (onRight)
                {
                    int stripW = (int)Math.Round(area.Width * StripFraction);
                    strip = new Rectangle(area.Right - stripW, area.Y, stripW, area.Height);
                    stageArea = new Rectangle(area.X, area.Y, Math.Max(0, area.Width - stripW - gap), area.Height);
                }
                else
                {
                    int stripH = (int)Math.Round(area.Height * StripFraction);
                    strip = new Rectangle(area.X, area.Bottom - stripH, area.Width, stripH);
                    stageArea = new Rectangle(area.X, area.Y, area.Width, Math.Max(0, area.Height - stripH - gap));
                }
            }

            var caption = new Rectangle(stageArea.X, stageArea.Y, stageArea.Width, Math.Min(captionHeight, stageArea.Height));
            var stageRect = new Rectangle(stageArea.X, caption.Bottom, stageArea.Width, Math.Max(0, stageArea.Height - caption.Height));
            var preview = Fit(stageRect, stageSource);
            var stripGrid = Grid(strip, others, captionHeight, gap);
            return new StageResult(caption, stageRect, preview, strip, onRight, stripGrid);
        }

        /// <summary>
        /// Picture-in-picture windows stacked along a corner of a monitor working area. Each window is
        /// <paramref name="width"/> wide, preview height from the source aspect plus a label strip;
        /// windows are <see cref="PipGap"/> apart and wrap into a new column at the far edge.
        /// </summary>
        public static IReadOnlyList<Rectangle> Pip(Rectangle workArea, IReadOnlyList<Size> sources, int width, int labelHeight, PipCorner corner, int gap = PipGap)
        {
            var result = new Rectangle[sources.Count];
            if (sources.Count == 0)
                return result;

            int maxW = Math.Max(1, workArea.Width - 2 * gap);
            int maxH = Math.Max(1, workArea.Height - 2 * gap);
            int w = Math.Max(1, Math.Min(width, maxW));
            bool right = corner == PipCorner.BottomRight || corner == PipCorner.TopRight;
            bool bottom = corner == PipCorner.BottomRight || corner == PipCorner.BottomLeft;

            int minX = workArea.Left + gap;
            int maxX = workArea.Right - gap - w;
            int colX = right ? maxX : minX;
            int top = workArea.Top + gap;
            int bot = workArea.Bottom - gap;
            int cursor = bottom ? bot : top;
            bool columnEmpty = true;

            for (int i = 0; i < sources.Count; i++)
            {
                var s = Normalize(sources[i]);
                int h = (int)Math.Round((double)w * s.Height / s.Width) + labelHeight;
                h = Math.Max(1, Math.Min(h, maxH));

                bool overflow = bottom ? cursor - h < top : cursor + h > bot;
                if (overflow && !columnEmpty)
                {
                    colX += right ? -(w + gap) : w + gap;
                    cursor = bottom ? bot : top;
                }

                int x = Math.Max(minX, Math.Min(colX, maxX));
                int y = bottom ? cursor - h : cursor;
                result[i] = new Rectangle(x, y, w, h);
                cursor = bottom ? y - gap : y + h + gap;
                columnEmpty = false;
            }
            return result;
        }

        /// <summary>
        /// True when a window at <paramref name="window"/> can be grabbed: its top strip (the title bar,
        /// <paramref name="stripHeight"/> px) lies on one working area for at least <paramref name="minVisible"/> px
        /// (or the whole width of a narrower window) and at least half the strip's height.
        /// </summary>
        public static bool IsReachable(Rectangle window, IEnumerable<Rectangle> workAreas, int stripHeight, int minVisible = 100)
        {
            if (window.Width <= 0 || window.Height <= 0)
                return false;
            var strip = new Rectangle(window.X, window.Y, window.Width, Math.Max(2, Math.Min(stripHeight, window.Height)));
            foreach (var wa in workAreas)
            {
                var visible = Rectangle.Intersect(wa, strip);
                if (visible.Width >= Math.Min(minVisible, window.Width) && visible.Height >= strip.Height / 2)
                    return true;
            }
            return false;
        }

        private static Size CellSize(Rectangle area, int cols, int rows, int gap)
        {
            int w = (area.Width - gap * (cols - 1)) / cols;
            int h = (area.Height - gap * (rows - 1)) / rows;
            return new Size(Math.Max(0, w), Math.Max(0, h));
        }

        private static PreviewCell MakeCell(Rectangle cell, Size source, int captionHeight)
        {
            int cap = Math.Min(captionHeight, cell.Height);
            var box = new Rectangle(cell.X, cell.Y + cap, cell.Width, cell.Height - cap);
            var fit = Fit(box, source);
            // Keep the caption directly above the preview: move both up together inside the cell.
            int blockTop = cell.Y + (cell.Height - cap - fit.Height) / 2;
            var preview = new Rectangle(fit.X, blockTop + cap, fit.Width, fit.Height);
            var caption = new Rectangle(fit.X, blockTop, fit.Width, cap);
            return new PreviewCell(cell, caption, preview);
        }
    }
}
