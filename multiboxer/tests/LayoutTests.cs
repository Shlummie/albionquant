using System;
using System.Collections.Generic;
using System.Drawing;
using System.Linq;
using AlbionMultiboxer;

namespace Multiboxer.Tests
{
    public static class LayoutTests
    {
        private const int Caption = 26;
        private const int Gap = 10;
        private static readonly Rectangle Wide = new Rectangle(12, 60, 1896, 960);

        private static List<Size> Sources(int n, Size s) => Enumerable.Repeat(s, n).ToList();

        public static void GridShapeFor1To9Clients()
        {
            var expected = new Dictionary<int, (int cols, int rows)>
            {
                [1] = (1, 1), [2] = (2, 1), [3] = (2, 2), [4] = (2, 2), [5] = (3, 2),
                [6] = (3, 2), [7] = (3, 3), [8] = (3, 3), [9] = (3, 3),
            };
            for (int n = 1; n <= 9; n++)
            {
                var grid = Layout.Grid(Wide, Sources(n, new Size(1280, 720)), Caption, Gap);
                Assert.Equal(expected[n], (grid.Columns, grid.Rows), "grid shape for " + n + " clients");
                Assert.Equal(n, grid.Cells.Count, "one cell per client for " + n);
                Assert.True(grid.Columns * grid.Rows >= n, "enough cells for " + n);
                Assert.True((grid.Columns - 1) * grid.Rows < n && grid.Columns * (grid.Rows - 1) < n, "no empty row/column for " + n);
            }
        }

        public static void GridMaximisesPreviewSize()
        {
            // Brute force: no other shape gives a bigger preview for uniform 16:9 sources.
            for (int n = 1; n <= 9; n++)
            {
                var grid = Layout.Grid(Wide, Sources(n, new Size(1920, 1080)), Caption, Gap);
                long chosen = (long)grid.Cells[0].Preview.Width * grid.Cells[0].Preview.Height;
                for (int cols = 1; cols <= n; cols++)
                {
                    int rows = (n + cols - 1) / cols;
                    int cw = (Wide.Width - Gap * (cols - 1)) / cols;
                    int ch = (Wide.Height - Gap * (rows - 1)) / rows - Caption;
                    var fit = Layout.Fit(new Rectangle(0, 0, cw, ch), new Size(16, 9));
                    Assert.True((long)fit.Width * fit.Height <= chosen + 2 * (fit.Width + fit.Height),
                        n + " clients: " + cols + "x" + rows + " would be larger than the chosen " + grid.Columns + "x" + grid.Rows);
                }
            }
        }

        public static void GridKeepsAspectAndStaysInsideArea()
        {
            var sources = new List<Size> { new Size(1280, 720), new Size(1024, 768), new Size(1920, 1080), new Size(800, 600), new Size(0, 0) };
            var grid = Layout.Grid(Wide, sources, Caption, Gap);
            for (int i = 0; i < sources.Count; i++)
            {
                var cell = grid.Cells[i];
                var src = Layout.Normalize(sources[i]);
                Assert.Near((double)src.Width / src.Height, (double)cell.Preview.Width / cell.Preview.Height, 0.02, "aspect kept for source " + i);
                Assert.True(Wide.Contains(cell.Cell), "cell inside area " + i);
                Assert.True(cell.Cell.Contains(cell.Preview) && cell.Cell.Contains(cell.Caption), "preview and caption inside cell " + i);
                Assert.Equal(cell.Preview.Top, cell.Caption.Bottom, "caption sits right above preview " + i);
                Assert.Equal(Caption, cell.Caption.Height, "caption row height " + i);
                for (int j = 0; j < i; j++)
                    Assert.False(grid.Cells[j].Cell.IntersectsWith(cell.Cell), "cells " + j + " and " + i + " overlap");
            }
        }

        public static void GridOnTallAreaStacksVertically()
        {
            var grid = Layout.Grid(new Rectangle(0, 0, 800, 1400), Sources(2, new Size(1280, 720)), Caption, Gap);
            Assert.Equal((1, 2), (grid.Columns, grid.Rows), "two clients in a tall area");
        }

        public static void GridCentresPartialLastRow()
        {
            var grid = Layout.Grid(Wide, Sources(3, new Size(1280, 720)), Caption, Gap);
            var last = grid.Cells[2].Cell;
            int left = last.Left - Wide.Left;
            int right = Wide.Right - last.Right;
            Assert.True(Math.Abs(left - right) <= 1, "lone cell in last row is centred");
        }

        public static void StageStripOnRightWhenWide()
        {
            var area = new Rectangle(0, 0, 1900, 1000); // 1.9 > 1.6
            var others = Sources(3, new Size(1280, 720));
            var stage = Layout.Stage(area, new Size(1280, 720), others, Caption, Gap);
            Assert.True(stage.StripOnRight, "wide area puts the strip on the right");
            Assert.Near(area.Width * 0.22, stage.Strip.Width, 1, "strip is 22% of the width");
            Assert.Equal(area.Right, stage.Strip.Right, "strip hugs the right edge");
            Assert.True(stage.StageRect.Right <= stage.Strip.Left - Gap, "stage left of strip with a gap");
            Assert.Equal(area.Height - Caption, stage.StageRect.Height, "stage uses full height below its caption");
            foreach (var cell in stage.StripGrid.Cells)
                Assert.True(stage.Strip.Contains(cell.Cell), "strip preview inside strip");
            Assert.True(stage.StageRect.Contains(stage.StagePreview), "stage thumbnail inside stage");
            Assert.Near(16.0 / 9, (double)stage.StagePreview.Width / stage.StagePreview.Height, 0.02, "stage thumbnail keeps aspect");
        }

        public static void StageStripAtBottomWhenNotWide()
        {
            var area = new Rectangle(10, 20, 1500, 1000); // 1.5 <= 1.6
            var stage = Layout.Stage(area, new Size(1280, 720), Sources(4, new Size(1280, 720)), Caption, Gap);
            Assert.False(stage.StripOnRight, "narrow area puts the strip at the bottom");
            Assert.Near(area.Height * 0.22, stage.Strip.Height, 1, "strip is 22% of the height");
            Assert.Equal(area.Bottom, stage.Strip.Bottom, "strip hugs the bottom edge");
            Assert.True(stage.StageRect.Bottom <= stage.Strip.Top - Gap, "stage above strip with a gap");
            Assert.Equal(area.Width, stage.StageRect.Width, "stage uses full width");
            Assert.Equal(4, stage.StripGrid.Cells.Count, "every other client in the strip");
            foreach (var cell in stage.StripGrid.Cells)
                Assert.True(stage.Strip.Contains(cell.Cell), "strip preview inside strip");
        }

        public static void StageWithOneClientUsesWholeArea()
        {
            var area = new Rectangle(0, 0, 1600, 900);
            var stage = Layout.Stage(area, new Size(1280, 720), new List<Size>(), Caption, Gap);
            Assert.True(stage.Strip.IsEmpty, "no strip without other clients");
            Assert.Equal(new Rectangle(0, Caption, 1600, 900 - Caption), stage.StageRect, "stage fills the area below its caption");
        }

        public static void PipStaysInsideWorkAreaForEveryCorner()
        {
            var workAreas = new[] { new Rectangle(0, 0, 1920, 1040), new Rectangle(1920, -200, 2560, 1400), new Rectangle(-1280, 0, 1280, 984) };
            foreach (var wa in workAreas)
            {
                foreach (PipCorner corner in Enum.GetValues(typeof(PipCorner)))
                {
                    var rects = Layout.Pip(wa, Sources(6, new Size(1280, 720)), 320, 24, corner);
                    Assert.Equal(6, rects.Count, "one PiP per client");
                    for (int i = 0; i < rects.Count; i++)
                    {
                        Assert.True(wa.Contains(rects[i]), corner + " #" + i + " " + rects[i] + " inside " + wa);
                        Assert.Equal(320, rects[i].Width, "PiP width");
                        Assert.Equal(180 + 24, rects[i].Height, "PiP height from aspect plus label");
                        for (int j = 0; j < i; j++)
                            Assert.False(rects[i].IntersectsWith(rects[j]), corner + " PiPs " + j + " and " + i + " overlap");
                    }

                    bool right = corner == PipCorner.BottomRight || corner == PipCorner.TopRight;
                    bool bottom = corner == PipCorner.BottomRight || corner == PipCorner.BottomLeft;
                    var first = rects[0];
                    Assert.Equal(right ? wa.Right - 8 : wa.Left + 8, right ? first.Right : first.Left, corner + " first PiP 8 px from the side");
                    Assert.Equal(bottom ? wa.Bottom - 8 : wa.Top + 8, bottom ? first.Bottom : first.Top, corner + " first PiP 8 px from the edge");
                    var second = rects[1];
                    int spacing = bottom ? first.Top - second.Bottom : second.Top - first.Bottom;
                    Assert.Equal(8, spacing, corner + " 8 px gap between stacked PiPs");
                }
            }
        }

        public static void PipWrapsIntoNewColumnAtEdge()
        {
            var wa = new Rectangle(0, 0, 1920, 600);
            foreach (PipCorner corner in Enum.GetValues(typeof(PipCorner)))
            {
                var rects = Layout.Pip(wa, Sources(5, new Size(1280, 720)), 320, 24, corner);
                // 204 px tall, 584 px usable: two per column.
                var columns = rects.Select(r => r.X).Distinct().ToList();
                Assert.Equal(3, columns.Count, corner + " wraps into three columns");
                Assert.Equal(rects[0].X, rects[1].X, corner + " first two share a column");
                Assert.True(rects[2].X != rects[0].X, corner + " third starts a new column");
                Assert.Equal(328, Math.Abs(rects[2].X - rects[0].X), corner + " columns are width + 8 apart");
                bool right = corner == PipCorner.BottomRight || corner == PipCorner.TopRight;
                Assert.True(right ? rects[2].X < rects[0].X : rects[2].X > rects[0].X, corner + " wraps away from the corner");
                foreach (var r in rects)
                    Assert.True(wa.Contains(r), corner + " " + r + " inside work area");
            }
        }

        public static void PipScalesWidthAndClampsToSmallAreas()
        {
            var wa = new Rectangle(0, 0, 300, 200);
            var rects = Layout.Pip(wa, Sources(3, new Size(1280, 720)), 480, 36, PipCorner.TopLeft);
            foreach (var r in rects)
                Assert.True(wa.Contains(r), "clamped PiP " + r + " inside tiny work area");
        }

        public static void SavedWindowNeedsAGrabbableTitleBar()
        {
            // 2560x1440 main (taskbar 40 px) plus a 1920x1080 monitor to its right.
            var workAreas = new[] { new Rectangle(0, 0, 2560, 1400), new Rectangle(2560, 0, 1920, 1040) };
            Assert.True(Layout.IsReachable(new Rectangle(100, 100, 1280, 820), workAreas, 40), "on the main monitor");
            Assert.True(Layout.IsReachable(new Rectangle(2400, 100, 1280, 820), workAreas, 40), "spanning two monitors");
            Assert.True(Layout.IsReachable(new Rectangle(-1100, 100, 1280, 820), workAreas, 40), "mostly off-screen but 180 px of title bar visible");
            Assert.False(Layout.IsReachable(new Rectangle(-1200, 100, 1280, 820), workAreas, 40), "only 80 px of title bar visible");
            Assert.False(Layout.IsReachable(new Rectangle(100, -800, 1280, 820), workAreas, 40), "title bar above every monitor, only the bottom edge shows");
            Assert.False(Layout.IsReachable(new Rectangle(100, 1390, 1280, 820), workAreas, 40), "title bar under the taskbar");
            Assert.False(Layout.IsReachable(new Rectangle(5000, 100, 1280, 820), workAreas, 40), "monitor unplugged");
        }
    }
}
