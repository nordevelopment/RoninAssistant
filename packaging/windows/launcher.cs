using System;
using System.Diagnostics;
using System.IO;
using System.Text;
using System.Windows.Forms;

namespace RoninAssistantLauncher
{
    internal static class Program
    {
        [STAThread]
        private static int Main(string[] args)
        {
            string rootDir = AppDomain.CurrentDomain.BaseDirectory.TrimEnd('\\', '/');
            string pythonwExe = Path.Combine(rootDir, "python", "pythonw.exe");
            string desktopScript = Path.Combine(rootDir, "app", "ui", "desktop.py");

            if (!File.Exists(pythonwExe) || !File.Exists(desktopScript))
            {
                string missing = !File.Exists(pythonwExe) ? pythonwExe : desktopScript;
                MessageBox.Show(
                    "Could not find required RoninAssistant files:\n" + missing +
                    "\n\nAn antivirus program may have blocked a file or the installation is incomplete. " +
                    "Please run the RoninAssistant installer again.",
                    "RoninAssistant - Startup Error",
                    MessageBoxButtons.OK,
                    MessageBoxIcon.Error
                );
                return 1;
            }

            var argBuilder = new StringBuilder();
            argBuilder.Append("-X utf8 ");
            argBuilder.Append(QuoteArgument(desktopScript));
            foreach (string arg in args)
            {
                argBuilder.Append(' ');
                argBuilder.Append(QuoteArgument(arg));
            }

            try
            {
                var startInfo = new ProcessStartInfo
                {
                    FileName = pythonwExe,
                    Arguments = argBuilder.ToString(),
                    WorkingDirectory = rootDir,
                    UseShellExecute = false,
                    CreateNoWindow = true,
                };
                startInfo.EnvironmentVariables["RONIN_ROOT_DIR"] = rootDir;
                startInfo.EnvironmentVariables["PYTHONUTF8"] = "1";

                Process.Start(startInfo);
                return 0;
            }
            catch (Exception ex)
            {
                MessageBox.Show(
                    "Failed to launch RoninAssistant:\n" + ex.Message,
                    "RoninAssistant - Startup Error",
                    MessageBoxButtons.OK,
                    MessageBoxIcon.Error
                );
                return 1;
            }
        }

        private static string QuoteArgument(string value)
        {
            if (string.IsNullOrEmpty(value))
            {
                return "\"\"";
            }

            var sb = new StringBuilder();
            sb.Append('"');
            int backslashes = 0;
            foreach (char ch in value)
            {
                if (ch == '\\')
                {
                    backslashes++;
                }
                else if (ch == '"')
                {
                    sb.Append('\\', backslashes * 2 + 1);
                    sb.Append('"');
                    backslashes = 0;
                }
                else
                {
                    if (backslashes > 0)
                    {
                        sb.Append('\\', backslashes);
                        backslashes = 0;
                    }
                    sb.Append(ch);
                }
            }
            if (backslashes > 0)
            {
                sb.Append('\\', backslashes * 2);
            }
            sb.Append('"');
            return sb.ToString();
        }
    }
}
