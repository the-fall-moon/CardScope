using System;
using System.Diagnostics;
using System.Drawing;
using System.IO;
using System.Threading.Tasks;
using System.Windows.Forms;
using Microsoft.Web.WebView2.Core;
using Microsoft.Web.WebView2.WinForms;

[assembly: System.Reflection.AssemblyProduct("CardScope")]
[assembly: System.Reflection.AssemblyTitle("CardScope 显存看板")]
[assembly: System.Reflection.AssemblyVersion("1.1.0.0")]

internal sealed class CardScope : Form
{
    const string NameText = "CardScope · 显存看板";
    static readonly string Home = AppDomain.CurrentDomain.BaseDirectory;
    readonly WebView2 view = new WebView2();
    readonly Label loading = new Label();
    Process service;
    bool closing;

    [STAThread]
    static void Main()
    {
        Application.EnableVisualStyles();
        Application.SetCompatibleTextRenderingDefault(false);
        using (var form = new CardScope())
            Application.Run(form);
    }

    CardScope()
    {
        Text = NameText;
        Icon = Icon.ExtractAssociatedIcon(Application.ExecutablePath);
        StartPosition = FormStartPosition.CenterScreen;
        var area = Screen.FromPoint(Cursor.Position).WorkingArea;
        float scale;
        using (var g = CreateGraphics()) scale = g.DpiX / 96f;
        MinimumSize = new Size((int)(440 * scale), (int)(350 * scale));
        Size = new Size(Math.Min((int)(1410 * scale), area.Width - 48),
                        Math.Min((int)(890 * scale), area.Height - 60));
        BackColor = Color.FromArgb(245, 247, 251);
        loading.Dock = DockStyle.Fill;
        loading.TextAlign = ContentAlignment.MiddleCenter;
        loading.Font = new Font("Microsoft YaHei UI", 12);
        loading.ForeColor = Color.FromArgb(66, 89, 213);
        loading.Text = "CardScope   ·   正在启动显存看板…";
        view.Dock = DockStyle.Fill;
        view.AllowExternalDrop = false;
        view.CreationProperties = new CoreWebView2CreationProperties {
            IsInPrivateModeEnabled = true,
            UserDataFolder = Path.Combine(Environment.GetFolderPath(
                Environment.SpecialFolder.LocalApplicationData), "CardScope", "WebView2")
        };
        Controls.Add(view);
        Controls.Add(loading);
        loading.BringToFront();
    }

    static string FindPython()
    {
        string local = Path.Combine(Home, ".venv", "Scripts", "python.exe");
        if (File.Exists(local)) return local;
        foreach (string entry in Environment.GetEnvironmentVariable("PATH").Split(';'))
        {
            string dir = entry.Trim().Trim('"');
            if (!Path.IsPathRooted(dir) || dir.EndsWith(@"\Microsoft\WindowsApps",
                    StringComparison.OrdinalIgnoreCase)) continue;
            string python = Path.Combine(dir, "python.exe");
            if (File.Exists(python)) return python;
        }
        throw new FileNotFoundException();
    }

    async Task<Uri> StartService()
    {
        var info = new ProcessStartInfo {
            FileName = FindPython(),
            Arguments = "-B app.py --desktop",
            WorkingDirectory = Home,
            UseShellExecute = false,
            CreateNoWindow = true,
            RedirectStandardInput = true,
            RedirectStandardOutput = true,
            RedirectStandardError = true
        };
        service = Process.Start(info);
        service.BeginErrorReadLine();
        var line = service.StandardOutput.ReadLineAsync();
        if (await Task.WhenAny(line, Task.Delay(20000)) != line)
            throw new TimeoutException();
        Uri url;
        if (!Uri.TryCreate(await line, UriKind.Absolute, out url) ||
            url.Scheme != "http" || url.Host != "127.0.0.1" || url.Fragment.Length < 32)
            throw new InvalidDataException();
        return url;
    }

    protected override async void OnShown(EventArgs e)
    {
        base.OnShown(e);
        string error = "采集服务未能启动。请检查应用目录是否完整、Python 和 requirements.txt 中的依赖是否已安装。";
        try
        {
            Uri url = await StartService();
            if (closing) return;
            error = "无法打开内置看板。请检查 Microsoft Edge WebView2 运行时及应用目录中的组件。";
            await view.EnsureCoreWebView2Async();
            if (closing) return;
            var core = view.CoreWebView2;
            core.Settings.AreDefaultContextMenusEnabled = false;
            core.Settings.AreDevToolsEnabled = false;
            core.Settings.IsPasswordAutosaveEnabled = false;
            core.Settings.IsGeneralAutofillEnabled = false;
            core.Settings.IsStatusBarEnabled = false;
            core.NewWindowRequested += (s, ev) => ev.Handled = true;
            core.NavigationStarting += (s, ev) => {
                if (!SamePage(url, ev.Uri)) ev.Cancel = true;
            };
            core.WebMessageReceived += (s, ev) => {
                if (closing || !SamePage(url, ev.Source)) return;
                switch (ev.TryGetWebMessageAsString())
                {
                    case "toggle-pin": TopMost = !TopMost; break;
                    case "read-pin": break;
                    default: return;
                }
                core.PostWebMessageAsString(TopMost ? "pinned" : "unpinned");
            };
            core.NavigationCompleted += (s, ev) => {
                if (closing) return;
                if (!ev.IsSuccess) { Fail("本地看板加载失败，请重新启动应用。"); return; }
                loading.Hide();
                view.Focus();
            };
            service.SynchronizingObject = this;
            service.Exited += (s, ev) => {
                if (!closing) Fail("采集服务意外退出，请重新打开看板。");
            };
            service.EnableRaisingEvents = true;
            core.Navigate(url.AbsoluteUri);
        }
        catch (Exception ex)
        {
            if (!closing) Fail(error + "\n\n" + ex.GetType().Name);
        }
    }

    static bool SamePage(Uri target, string source)
    {
        Uri address;
        return Uri.TryCreate(source, UriKind.Absolute, out address) &&
            address.GetLeftPart(UriPartial.Path) == target.GetLeftPart(UriPartial.Path);
    }

    void Fail(string message)
    {
        if (closing) return;
        MessageBox.Show(this, message, NameText, MessageBoxButtons.OK, MessageBoxIcon.Error);
        Close();
    }

    protected override void OnFormClosed(FormClosedEventArgs e)
    {
        closing = true;
        if (service != null)
        {
            service.EnableRaisingEvents = false;
            service.StandardInput.Close();
            view.Dispose();
            if (!service.WaitForExit(1500))
            {
                try { service.Kill(); } catch (InvalidOperationException) { }
                service.WaitForExit(1000);
            }
            service.Dispose();
        }
        base.OnFormClosed(e);
    }
}
