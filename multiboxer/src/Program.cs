using System;
using System.Threading;
using System.Windows.Forms;

namespace AlbionMultiboxer
{
    internal static class Program
    {
        /// <summary>Set by the main form so unhandled exceptions can still put client windows back.</summary>
        internal static WindowMover? Mover;

        private static int _crashing;

        [STAThread]
        private static int Main()
        {
            using (var mutex = new Mutex(true, @"Local\Siphoned.AlbionMultiboxer", out bool first))
            {
                if (!first)
                {
                    MessageBox.Show("Albion Multiboxer is already running.", "Albion Multiboxer", MessageBoxButtons.OK, MessageBoxIcon.Information);
                    return 1;
                }

                Application.SetUnhandledExceptionMode(UnhandledExceptionMode.CatchException);
                Application.ThreadException += (s, e) => Crash(e.Exception, true);
                AppDomain.CurrentDomain.UnhandledException += (s, e) => Crash(e.ExceptionObject as Exception, false);

                Application.EnableVisualStyles();
                Application.SetCompatibleTextRenderingDefault(false);
                try
                {
                    Application.Run(new MainForm());
                }
                catch (Exception ex)
                {
                    // Errors while building or first showing the form happen outside the message loop, so
                    // ThreadException never sees them; without this the app would vanish without a word.
                    Crash(ex, true);
                    return 1;
                }
                GC.KeepAlive(mutex);
                return 0;
            }
        }

        private static void RestoreWindowsQuietly()
        {
            try
            {
                Mover?.RestoreAll();
            }
            catch (Exception)
            {
                // Best effort while crashing.
            }
        }

        private static void Crash(Exception? ex, bool canShowMessage)
        {
            // MessageBox runs a message loop; timers keep firing, so a repeating error must not stack dialogs.
            if (Interlocked.Exchange(ref _crashing, 1) != 0)
                return;
            RestoreWindowsQuietly();
            if (canShowMessage)
            {
                MessageBox.Show("Albion Multiboxer hit an unexpected error and will close. Your Albion windows were put back.\n\n"
                    + (ex?.Message ?? "Unknown error"), "Albion Multiboxer", MessageBoxButtons.OK, MessageBoxIcon.Error);
                Application.Exit();
            }
        }
    }
}
