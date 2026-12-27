using System;
using System.Collections.Generic;
using System.Linq;
using System.Threading.Tasks;
using System.Windows;
using System.Windows.Controls;
using System.Windows.Controls.Primitives;
using System.Windows.Input;
using System.Windows.Markup;
using System.Windows.Media;
using System.Windows.Media.Effects;
using System.Windows.Threading;

[assembly: System.Reflection.AssemblyProduct("CardScope")]
[assembly: System.Reflection.AssemblyTitle("CardScope 显存看板")]
[assembly: System.Reflection.AssemblyVersion("1.2.1.0")]

internal sealed partial class CardScope
{
    readonly Window window;
    readonly Collector collector = new Collector();
    readonly List<Node> examples = Demo.Examples();
    readonly List<Node> servers = new List<Node>();
    readonly DispatcherTimer poll = new DispatcherTimer();
    readonly DispatcherTimer toast = new DispatcherTimer { Interval = TimeSpan.FromSeconds(3) };
    bool demo, managing, loaded, closing, formBusy, renderPending, canSave;
    string fingerprint = "";
    Node selected, removing;
    string filter;
    IInputElement previousFocus;
    readonly HashSet<int> expanded = new HashSet<int>();
    readonly bool temporary;

    [STAThread]
    static void Main(string[] args)
    {
        try
        {
            var app = new Application();
            var board = new CardScope(args.Contains("--temporary"));
            app.Run(board.window);
        }
        catch (Exception ex)
        {
            MessageBox.Show("窗口启动失败（" + ex.GetBaseException().GetType().Name + "）。请重新下载完整的应用。", "CardScope", MessageBoxButton.OK, MessageBoxImage.Error);
        }
    }

    T Get<T>(string name) where T : class { return (T)window.FindName(name); }
    void Text(string name, string value) { Get<TextBlock>(name).Text = value; }
    void Show(string name, bool visible)
    {
        Get<UIElement>(name).Visibility = visible ? Visibility.Visible : Visibility.Collapsed;
    }
    static Brush Paint(string hex)
    {
        var brush = (SolidColorBrush)new BrushConverter().ConvertFromString(hex);
        brush.Freeze();
        return brush;
    }
    Style StyleFor(string key) { return (Style)window.FindResource(key); }
    List<Node> Current { get { return demo ? examples : servers; } }
    bool OverlayVisible { get { return Get<Grid>("Overlay").Visibility == Visibility.Visible; } }

    CardScope(bool temporary)
    {
        this.temporary = temporary;
        using (var source = Collector.Resource("Window.xaml"))
            window = (Window)XamlReader.Load(source);
        window.Width = Math.Min(1410, SystemParameters.WorkArea.Width - 36);
        window.Height = Math.Min(920, SystemParameters.WorkArea.Height - 36);
        window.AddHandler(Button.ClickEvent, new RoutedEventHandler(Click));
        window.SizeChanged += (s, e) => Layout();
        window.ContentRendered += Start;
        window.Closed += (s, e) => {
            closing = true;
            poll.Stop();
            toast.Stop();
            collector.Dispose();
        };
        window.PreviewKeyDown += (s, e) => {
            if (e.Key == Key.Escape && OverlayVisible && !Get<ComboBox>("Interval").IsDropDownOpen)
            {
                ClosePanel();
                e.Handled = true;
            }
            if (e.Key == Key.F5 && loaded && !demo && !formBusy)
            {
                if (selected == null) Refresh(); else Sample(selected);
                e.Handled = true;
            }
        };
        window.StateChanged += (s, e) => {
            if (window.WindowState != WindowState.Minimized && loaded && poll.IsEnabled && !demo)
            {
                long now = DateTimeOffset.UtcNow.ToUnixTimeMilliseconds();
                foreach (var n in servers)
                    if (n.Data == null || now - n.Data.time >= poll.Interval.TotalMilliseconds)
                        Sample(n);
                Schedule();
            }
        };
        Get<TextBox>("Search").TextChanged += (s, e) => RenderRows();
        Get<ComboBox>("Status").SelectionChanged += (s, e) => RenderRows();
        Get<ComboBox>("Interval").SelectionChanged += (s, e) => Schedule();
        foreach (string key in new[] { "Alias", "Host", "Port", "User" })
            Get<TextBox>(key).TextChanged += (s, e) => ResetPin();
        Get<PasswordBox>("Password").PasswordChanged += (s, e) => ResetPin();
        Get<ListBox>("Servers").MouseLeftButtonUp += ClickRow;
        // The horizontal card strips and selectable text have their own scroll
        // viewers. Keep the wheel moving the enclosing list under the pointer.
        Get<ListBox>("Servers").PreviewMouseWheel += (s, e) => Scroll(Get<ScrollViewer>("Page"), e);
        Get<StackPanel>("TaskList").PreviewMouseWheel += (s, e) => Scroll(Get<ScrollViewer>("TaskScroll"), e);
        poll.Tick += (s, e) => {
            if (window.WindowState != WindowState.Minimized &&
                !(selected != null && Keyboard.FocusedElement is TextBox &&
                  ((TextBox)Keyboard.FocusedElement).SelectionLength > 0))
                Refresh();
        };
        toast.Tick += (s, e) => { toast.Stop(); Show("Toast", false); };
        collector.Disconnected += () => {
            poll.Stop();
            if (!closing) Notify("采集程序意外退出，请重新打开应用");
        };
        Get<Grid>("Dashboard").IsEnabled = false;
    }

    async void Start(object sender, EventArgs e)
    {
        window.ContentRendered -= Start;
        try
        {
            await collector.Start(temporary);
            if (closing) return;
            var response = await collector.Request("list");
            if (closing) return;
            if (response.error != null) throw new InvalidOperationException();
            servers.AddRange(response.nodes);
            canSave = response.save;
            demo = servers.Count == 0;
            loaded = true;
            Get<Grid>("Dashboard").IsEnabled = true;
            Render();
            Schedule();
            Refresh();
        }
        catch (Exception error)
        {
            if (closing) return;
            MessageBox.Show(window, "无法启动内置采集程序，请检查临时目录可写、空间充足，并使用保存配置的 Windows 账户。\n" +
                error.GetBaseException().GetType().Name, "CardScope", MessageBoxButton.OK, MessageBoxImage.Error);
            window.Close();
        }
    }

    void Layout()
    {
        double w = window.ActualWidth;
        window.Tag = w < 950 ? "compact" : "wide";
        var top = Get<DockPanel>("Top");
        top.Margin = Get<StackPanel>("Content").Margin = new Thickness(Math.Max(12, w * 0.028), 0, Math.Max(12, w * 0.028), 0);
        Show("Wordmark", w >= 680);
        Show("Legend", w >= 935 && !managing);
        Show("Footer", w >= 620 && !managing);
        Show("Updated", w >= 690 && !demo);
        Show("DemoGlyph", w >= 560);
        Get<Button>("Monitor").Margin = new Thickness(w < 680 ? 10 : 4,0,w < 560 ? 5 : 22,0);
        Get<Button>("Demo").Margin = new Thickness(0,0,w < 560 ? 2 : 12,0);
        Get<TextBox>("Search").Width = w < 560 ? 110 : 202;
        Text("SearchHint", w < 560 ? "搜索服务器" : "搜索名称、IP 或型号");
        Get<UniformGrid>("Stats").Columns = w < 900 ? 2 : 4;
        foreach (string n in new[] { "HostsIcon", "DevicesIcon", "UsageIcon", "TasksIcon" })
            Show(n, w >= 1080 || (w >= 650 && w < 900));
        // Leave a clickable strip even when the window is narrower than the drawer.
        Get<Border>("Drawer").Width = Math.Min(790, Math.Max(1, Get<Grid>("Dashboard").ActualWidth - 48));
        Get<Border>("Editor").MaxHeight = Math.Min(650, Math.Max(250, window.ActualHeight - 68));
    }

    static void Scroll(ScrollViewer viewer, MouseWheelEventArgs e)
    {
        viewer.RaiseEvent(new MouseWheelEventArgs(e.MouseDevice, e.Timestamp, e.Delta) {
            RoutedEvent = UIElement.MouseWheelEvent
        });
        e.Handled = true;
    }

    void Notify(string text)
    {
        Text("ToastText", text);
        Show("Toast", true);
        toast.Stop();
        toast.Start();
    }

    void Schedule()
    {
        poll.Stop();
        var option = (ComboBoxItem)Get<ComboBox>("Interval").SelectedItem;
        int seconds = int.Parse((string)option.Tag);
        if (seconds == 0) return;
        poll.Interval = TimeSpan.FromSeconds(seconds);
        poll.Start();
    }

    void Refresh()
    {
        if (demo) return;
        foreach (var node in servers) Sample(node);
    }

    async void Sample(Node n)
    {
        if (n == null || n.Busy || n.IsDemo || !servers.Contains(n)) return;
        n.Busy = true;
        QueueRender();
        if (selected == n) Get<Button>("Resample").IsEnabled = false;
        var result = await collector.Request("sample", new { id = n.id });
        if (closing || !servers.Contains(n)) return;
        n.Busy = false;
        n.Error = result.error;
        if (result.error == null) n.Data = result;
        n.Updated();
        QueueRender();
        if (selected == n) RenderDetails(false);
    }

    void QueueRender()
    {
        if (renderPending) return;
        renderPending = true;
        window.Dispatcher.BeginInvoke(DispatcherPriority.Render, new Action(() => {
            renderPending = false;
            if (!closing) { RenderStats(); RenderRows(); }
        }));
    }

    void ResetFilters()
    {
        Get<TextBox>("Search").Clear();
        Get<ComboBox>("Status").SelectedIndex = 0;
    }

    void Render()
    {
        Text("Heading", managing ? "服务器管理" : "显存概览");
        foreach (string item in new[] { "Manage", "Monitor" })
        {
            var btn = Get<Button>(item);
            bool active = (item == "Manage") == managing;
            btn.Foreground = (Brush)window.FindResource(active ? "Brand" : "Muted");
            btn.FontWeight = active ? FontWeights.SemiBold : FontWeights.Normal;
            btn.BorderBrush = active ? btn.Foreground : Brushes.Transparent;
        }
        Get<ListBox>("Servers").Tag = managing ? "manage" : "monitor";
        Text("DemoGlyph", demo ? "\uE8BB" : "\uE768");
        Text("DemoText", demo ? "退出演示" : "查看演示");
        Show("DemoMark",demo);
        Show("RefreshTools",!demo);
        Layout();
        RenderStats();
        RenderRows();
    }

    void RenderStats()
    {
        var online = Current.Where(n => n.Online).ToList();
        var cards = online.SelectMany(n => n.Data.cards).ToList();
        var valid = cards.Where(c => c.Known).ToList();
        var used = valid.Sum(c => (double)c.used.Value);
        var total = valid.Sum(c => (double)c.total.Value);
        int count = online.Sum(n => n.Data.jobs.Select(j => j.pid).Distinct().Count());
        Text("Hosts",online.Count.ToString());
        Text("HostsUnit","/ " + Current.Count + " 台");
        Text("Devices",cards.Count.ToString());
        Text("DevicesUnit","张");
        Text("Tasks",online.Any() ? count.ToString() : "—");
        Text("TasksUnit","个");
        Text("UsageTitle",cards.Count == valid.Count ? "显存用量" : "显存用量 · 部分");
        Text("Usage",total > 0 ? Format.GiB(used) : "—");
        Text("UsageUnit",total > 0 ? "/ " + Format.GiB(total) + " GiB" : "GiB");
        double share = total > 0 ? Math.Min(1, used / total) : 0;
        Text("Percent",total > 0 ? Math.Round(share*100,MidpointRounding.AwayFromZero) + "%" : "—");
        double angle = 2 * Math.PI * Math.Min(.9999999,share);
        var end = new Point(27 + Math.Sin(angle)*23, 27 - Math.Cos(angle)*23);
        var curve = new ArcSegment(end, new Size(23,23),0,share > .5,SweepDirection.Clockwise,true);
        Get<System.Windows.Shapes.Path>("Ring").Data = share <= 0 ? null :
            new PathGeometry(new[] {new PathFigure(new Point(27,4),new PathSegment[] {curve},false)});
        int busy = Current.Count(n => n.Busy);
        Text("Updated", busy > 0 ? "正在采集 · 剩余 " + busy + " 台" :
             online.Any() ? "更新于 " + Format.Time(online.Max(n => n.Data.time)) : "");
    }

    void RenderRows()
    {
        var q = Get<TextBox>("Search").Text.Trim();
        Show("Placeholder",q.Length == 0);
        int status = Get<ComboBox>("Status").SelectedIndex;
        var rows = Current.Where(n =>
            (n.name + " " + n.host + " " + n.Models).IndexOf(q, StringComparison.OrdinalIgnoreCase) >= 0 &&
            (status == 0 || status == 1 && n.Online || status == 2 && n.Error != null ||
            status == 3 && n.Online && n.Data.cards.Any(c => c.Percentage >= 80))).ToList();
        var list = Get<ListBox>("Servers");
        var prior = list.ItemsSource as List<Node>;
        if (prior == null || !rows.SequenceEqual(prior)) list.ItemsSource = rows;
        Text("Count", rows.Count.ToString());
        Show("Empty", rows.Count == 0);
        Text("NoResults", Current.Count == 0 ? "连接第一台服务器" : "没有符合条件的服务器");
        Get<Button>("Reset").Content = Current.Count == 0 ? "添加服务器" : "清除筛选";
    }

    void ClickRow(object sender, MouseButtonEventArgs e)
    {
        if (e.Handled || OverlayVisible) return;
        var row = ItemsControl.ContainerFromElement((ListBox)sender, e.OriginalSource as DependencyObject) as ListBoxItem;
        if (row != null && row.DataContext is Node) Open((Node)row.DataContext, null);
    }

    void Click(object sender, RoutedEventArgs e)
    {
        Button button = e.OriginalSource as Button;
        if (button == null) return;
        switch (button.Tag as string)
        {
            case "monitor": case "manage":
                managing = (string)button.Tag == "manage";
                Render();
                break;
            case "pin":
                window.Topmost = !window.Topmost;
                Text("PinText", window.Topmost ? "已置顶" : "窗口置顶");
                button.Background = window.Topmost ? Paint("#EDF1FF") : Brushes.White;
                button.Foreground = window.Topmost ? Paint("#4259D5") : Paint("#52627D");
                button.ToolTip = window.Topmost ? "取消窗口置顶" : "让窗口保持在其他应用上方";
                break;
            case "demo":
                demo = !demo;
                managing = false;
                ResetFilters();
                Render();
                Refresh();
                break;
            case "refresh": Refresh(); break;
            case "resample": Sample(selected); break;
            case "retry": Sample(button.DataContext as Node); break;
            case "open": Open((Node)button.DataContext, null); break;
            case "card":
                var card = (Device)button.DataContext;
                var owner = Current.FirstOrDefault(n => n.Data != null && n.Data.cards.Contains(card));
                if (owner != null) Open(owner,card.id);
                break;
            case "backdrop": if (selected != null) ClosePanel(); break;
            case "close": ClosePanel(); break;
            case "reset":
                if (Current.Count > 0) { ResetFilters(); break; }
                ShowEditor();
                break;
            case "add": ShowEditor(); break;
            case "submit": Connect(); break;
            case "remove":
                removing = (Node)button.DataContext;
                Text("Question","从看板移除 " + removing.name + " 和已保存的连接信息？远端任务将继续运行。");
                ShowPanel("RemovePrompt", "CancelRemove");
                break;
            case "delete": Remove(); break;
        }
    }

    void ShowPanel(string name, string focus)
    {
        previousFocus = Keyboard.FocusedElement;
        foreach (string panel in new[] { "Drawer", "Editor", "RemovePrompt" }) Show(panel, name == panel);
        var dashboard = Get<Grid>("Dashboard");
        dashboard.Effect = new BlurEffect { Radius = 6 };
        dashboard.IsEnabled = false;
        Get<Button>("Backdrop").Cursor = name == "Drawer" ? Cursors.Hand : Cursors.Arrow;
        Show("Overlay",true);
        Layout();
        window.Dispatcher.BeginInvoke(DispatcherPriority.Input, new Action(() => {
            if (OverlayVisible && Get<UIElement>(name).IsVisible) Get<Control>(focus).Focus();
        }));
    }

    void ClosePanel()
    {
        if (formBusy || !OverlayVisible) return;
        Show("Overlay",false);
        var dashboard = Get<Grid>("Dashboard");
        dashboard.Effect = null;
        dashboard.IsEnabled = true;
        selected = null;
        removing = null;
        expanded.Clear();
        Get<StackPanel>("TaskList").Children.Clear();
        Text("Owners","");
        Get<PasswordBox>("Password").Clear();
        if (previousFocus != null) Keyboard.Focus(previousFocus);
        previousFocus = null;
    }

    void ShowEditor()
    {
        foreach (string key in new[] { "Alias", "Host", "User" }) Get<TextBox>(key).Clear();
        Get<TextBox>("Port").Text = "22";
        Get<PasswordBox>("Password").Clear();
        Get<CheckBox>("Save").IsChecked = false;
        Show("Save",canSave);
        ResetPin();
        ShowPanel("Editor","Alias");
    }

    void ResetPin()
    {
        fingerprint = "";
        Show("Fingerprint",false);
        Text("FormError","");
        Get<Button>("Submit").Content = "连接并添加";
    }

    async void Connect()
    {
        if (formBusy || !Get<Border>("Editor").IsVisible) return;
        formBusy = true;
        Get<StackPanel>("Fields").IsEnabled = false;
        Get<Button>("Submit").IsEnabled = false;
        Get<Button>("Submit").Content = "正在连接…";
        Text("FormError","");
        var reply = await collector.Request("add", new {
            name = Get<TextBox>("Alias").Text.Trim(),
            host = Get<TextBox>("Host").Text.Trim(),
            port = Get<TextBox>("Port").Text.Trim(),
            user = Get<TextBox>("User").Text.Trim(),
            password = Get<PasswordBox>("Password").Password,
            remember = Get<CheckBox>("Save").IsChecked == true, fingerprint
        });
        if (closing) return;
        formBusy = false;
        Get<StackPanel>("Fields").IsEnabled = true;
        Get<Button>("Submit").IsEnabled = true;
        ResetPin();
        if (reply.fingerprint != null)
        {
            fingerprint = reply.fingerprint;
            Show("Fingerprint",true);
            Get<TextBox>("Fingerprint").Text = "首次连接，请向管理员核实 SSH 主机指纹后再登录。\n" + fingerprint;
            Get<Button>("Submit").Content = "确认指纹并连接";
            return;
        }
        if (reply.error != null) { Text("FormError",reply.error); return; }
        reply.node.Data = reply.sample;
        servers.Add(reply.node);
        demo = false;
        ClosePanel();
        ResetFilters();
        Render();
        Notify("已连接 " + reply.node.name);
    }

    async void Remove()
    {
        if (formBusy || removing == null || removing.IsDemo) return;
        formBusy = true;
        Get<Button>("Delete").IsEnabled = false;
        var reply = await collector.Request("remove",new { id = removing.id });
        if (closing) return;
        formBusy = false;
        Get<Button>("Delete").IsEnabled = true;
        if (reply.error != null) { Notify(reply.error); return; }
        servers.Remove(removing);
        ClosePanel();
        Render();
    }
}
