using System;
using System.Collections.Generic;
using System.Linq;
using System.Windows;
using System.Windows.Controls;
using System.Windows.Input;
using System.Windows.Media;

internal sealed partial class CardScope
{
    void Open(Node node, string device)
    {
        selected = node;
        filter = device;
        expanded.Clear();
        ShowPanel("Drawer","CloseDetails");
        RenderDetails(true);
    }

    void RenderDetails(bool reset)
    {
        var n = selected;
        var d = n.Data;
        var scroller = Get<ScrollViewer>("TaskScroll");
        double offset = reset ? 0 : scroller.VerticalOffset;
        Text("Identity",n.name + (n.IsDemo ? " · 演示" : ""));
        Text("Meta",Format.Join("  ·  ", n.Address, n.Models, d == null ? "" : Format.Time(d.time),
            n.Busy ? "正在刷新…" : ""));
        Show("Resample",!n.IsDemo);
        Get<Button>("Resample").IsEnabled = !n.Busy;
        Text("DetailWarning",n.Warning);
        Show("DetailWarning",n.Warning != "");
        var chips = Get<WrapPanel>("Chips");
        var list = Get<StackPanel>("TaskList");
        chips.Children.Clear();
        list.Children.Clear();
        Text("TaskCount","—");
        Show("Owners",false);
        if (d == null) return;
        if (filter != null && !d.cards.Any(card => card.id == filter)) filter = null;
        foreach (string id in new string[] { null }.Concat(d.cards.Select(c => c.id)))
        {
            var chip = new Button {
                Content = id ?? "全部设备", Padding = new Thickness(10,6,10,6),
                FontSize = 12, Margin = new Thickness(0,0,7,7)
            };
            if (id == filter)
            {
                chip.Background = Paint("#E9EDFF");
                chip.Foreground = Paint("#4259D5");
                chip.BorderBrush = Paint("#A3B0FA");
                chip.FontWeight = FontWeights.SemiBold;
            }
            chip.Click += (s,e) => { filter = id; RenderDetails(true); };
            chips.Children.Add(chip);
        }
        var allocations = d.jobs.ToLookup(j => j.pid);
        var tasks = d.tasks.Where(t => filter == null || allocations[t.pid].Any(j => j.device == filter)).ToList();
        var owners = tasks.Select(t => Format.Join(" · ",t.user,t.ContainerName)).Where(s => s != "").Distinct().ToList();
        Text("TaskCount",tasks.Count.ToString());
        Text("Owners","账号与容器　" + string.Join("，",owners));
        Show("Owners",owners.Count > 0);
        if (tasks.Count == 0)
            list.Children.Add(new TextBlock {
                Text = "驱动未报告占卡进程", Style = StyleFor("Small"),
                HorizontalAlignment = HorizontalAlignment.Center, Margin = new Thickness(0,42,0,0)
            });
        foreach (var task in tasks) list.Children.Add(TaskCard(task, allocations[task.pid]));
        scroller.ScrollToVerticalOffset(offset);
    }

    static TextBlock Info(string text, string color, double size, bool bold)
    {
        return new TextBlock {
            Text = text, Foreground = Paint(color), FontSize = size, TextWrapping = TextWrapping.Wrap,
            VerticalAlignment = VerticalAlignment.Center, FontWeight = bold ? FontWeights.SemiBold : FontWeights.Normal,
            Margin = new Thickness(0,0,10,0)
        };
    }

    Border TaskCard(ProcessInfo t, IEnumerable<Allocation> jobs)
    {
        var box = new StackPanel();
        var top = new DockPanel { Margin = new Thickness(0,0,0,13) };
        var usage = Info(string.Join("　", jobs.Select(j => j.Label)), "#4259D5", 13, true);
        usage.MaxWidth = Math.Min(310, Math.Max(130, window.ActualWidth / 4));
        usage.Margin = new Thickness(8,0,0,0);
        DockPanel.SetDock(usage, Dock.Right);
        top.Children.Add(usage);
        var identity = new WrapPanel();
        identity.Children.Add(Info("PID " + t.pid, "#19243A", 16, true));
        if (!string.IsNullOrEmpty(t.user)) identity.Children.Add(Info(t.user, "#637189", 13, false));
        if (!string.IsNullOrEmpty(t.Scope))
        {
            var value = Info(t.Scope, "#5263C1", 12, false);
            value.Margin = new Thickness(0);
            identity.Children.Add(new Border {
                Background = Paint("#E8ECFF"), CornerRadius = new CornerRadius(5),
                Child = value, Padding = new Thickness(8,3,8,3), ToolTip = t.container
            });
        }
        top.Children.Add(identity);
        box.Children.Add(top);
        if (!string.IsNullOrEmpty(t.warning)) box.Children.Add(Info(t.warning, "#B6531B",13,false));
        AddField(box, "启动目录（已标记）", t.launch);
        AddField(box, t.pwd != null && t.pwd == t.cwd ? "工作目录 · PWD 一致" : "当前工作目录", t.cwd ?? "不可读");
        if (t.pwd != t.cwd) AddField(box, "启动环境 PWD", t.pwd);
        AddField(box, "可执行文件", t.exe);
        AddField(box, "完整命令", t.command ?? "命令不可读或进程已退出", true);
        if (t.parent != null && !string.IsNullOrEmpty(t.parent.command))
        {
            var parent = new StackPanel { Margin = new Thickness(0,7,0,0) };
            AddField(parent,"父进程工作目录",t.parent.cwd);
            AddField(parent,"父进程完整命令",t.parent.command,true);
            var more = new Expander {
                Header = "父进程 · PID " + t.parent.pid, Content = parent,
                FontSize = 13, Margin = new Thickness(0,9,0,0), Foreground = Paint("#4259D5"),
                IsExpanded = expanded.Contains(t.pid), HorizontalContentAlignment = HorizontalAlignment.Stretch
            };
            more.Expanded += (s,e) => expanded.Add(t.pid);
            more.Collapsed += (s,e) => expanded.Remove(t.pid);
            box.Children.Add(more);
        }
        return new Border {
            Child = box, Style = StyleFor("Panel"), Padding = new Thickness(19,17,19,17), Margin = new Thickness(0,0,0,14)
        };
    }

    void AddField(Panel panel, string label, string value, bool code = false)
    {
        if (string.IsNullOrEmpty(value)) return;
        var row = new DockPanel { Margin = new Thickness(0,1,0,4) };
        var key = Info(label, "#637189", 13, false);
        key.Margin = new Thickness(0,5,6,6);
        key.VerticalAlignment = VerticalAlignment.Top;
        if (code || window.ActualWidth < 620) DockPanel.SetDock(key, Dock.Top);
        else key.Width = 138;
        row.Children.Add(key);
        var fields = new DockPanel();
        var copy = new Button {
            Content = "\uE8C8", FontFamily = new FontFamily("Segoe MDL2 Assets"), FontSize = 15,
            Style = StyleFor("Flat"), ToolTip = "复制" + label, VerticalAlignment = VerticalAlignment.Top
        };
        System.Windows.Automation.AutomationProperties.SetName(copy, "复制" + label);
        copy.Click += (s,e) => {
            try { Clipboard.SetText(value); Notify("已复制"); }
            catch (System.Runtime.InteropServices.ExternalException) { Notify("剪贴板正被使用，请稍后重试"); }
        };
        DockPanel.SetDock(copy,Dock.Right);
        fields.Children.Add(copy);
        var text = new TextBox {
            Text = value, FontFamily = new FontFamily("Consolas, Microsoft YaHei UI"),
            Foreground = Paint("#19243A"), FontSize = 13, IsReadOnly = true,
            Background = Brushes.Transparent, BorderThickness = new Thickness(0),
            Padding = new Thickness(0,4,0,4), TextWrapping = TextWrapping.Wrap,
            AcceptsReturn = true, IsUndoEnabled = false
        };
        TextBlock.SetLineHeight(text, 21);
        fields.Children.Add(text);
        row.Children.Add(new Border {
            Child = fields, Background = code ? Paint("#F0F4FA") : Brushes.Transparent,
            CornerRadius = new CornerRadius(7), Padding = code ? new Thickness(9,7,6,7) : new Thickness(0)
        });
        panel.Children.Add(row);
    }
}
