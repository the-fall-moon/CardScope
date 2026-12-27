using System;
using System.Collections.Generic;
using System.ComponentModel;
using System.Globalization;
using System.Linq;

internal static class Format
{
    public static string Number(double n) { return n.ToString("#,0.#", CultureInfo.InvariantCulture); }
    public static string GiB(double mb) { return Number(mb / 1024); }
    public static string Time(long ms)
    {
        return DateTimeOffset.FromUnixTimeMilliseconds(ms).LocalDateTime.ToString("HH:mm:ss");
    }
    public static string Join(string separator, params string[] fields)
    {
        return string.Join(separator, fields.Where(f => !string.IsNullOrEmpty(f)));
    }
}

public class Node : INotifyPropertyChanged
{
    public event PropertyChangedEventHandler PropertyChanged;
    public void Updated()
    {
        if (PropertyChanged != null) PropertyChanged(this, new PropertyChangedEventArgs(""));
    }
    public string id { get; set; }
    public string name { get; set; }
    public string user { get; set; }
    public string host { get; set; }
    public int port { get; set; }
    public bool remember { get; set; }
    public bool IsDemo { get; set; }
    public Reading Data { get; set; }
    public string Error { get; set; }
    public bool Busy { get; set; }
    public bool Online { get { return Data != null && string.IsNullOrEmpty(Error); } }
    public string Status { get { return Online ? "#11B587" : Error != null ? "#E55B5E" : "#AAB3C4"; } }
    public string Address { get {
        if (port == 22) return host;
        return (host.Contains(":") ? "[" + host + "]" : host) + ":" + port;
    } }
    public string Models { get {
        return Data == null ? "" : string.Join(" / ", Data.cards.Select(card => card.model).Distinct());
    } }
    public string Access { get { return "SSH    " + user + "  ·  " + port; } }
    public string Storage { get { return IsDemo ? "演示数据" : remember ? "本机加密保存" : "本次运行"; } }
    public string Warning { get {
        if (!string.IsNullOrEmpty(Error))
            return Error + (Data == null ? "" : " · 显示上次采样（" + Format.Time(Data.time) + "），数据可能已过期");
        return Data == null ? "正在连接服务器…" : string.Join(" · ", Data.warnings);
    } }
}

public class Device
{
    public string id { get; set; }
    public string model { get; set; }
    public int? used { get; set; }
    public int? total { get; set; }
    public bool Known { get { return used.HasValue && total > 0; } }
    public double Ratio { get { return Known ? Math.Min(1, (double)used.Value / total.Value) : 0; } }
    public int Percentage { get { return (int)Math.Round(100 * Ratio, MidpointRounding.AwayFromZero); } }
    public string Percent { get { return Known ? Percentage + "%" : "—"; } }
    public string Memory { get {
        return Known ? Format.GiB(used.Value) + " / " + Format.GiB(total.Value) + " GiB" : "显存不可用";
    } }
    public string Hint { get { return model + " · " + id + (Known ? " · " + used + " / " + total + " MiB" : ""); } }
    public string Fill { get { return Percentage >= 80 ? "#F29639" : Percentage >= 50 ? "#6276EB" : "#12AA89"; } }
    public string Ink { get { return Percentage >= 80 ? "#C26413" : Percentage >= 50 ? "#465BCC" : "#068166"; } }
}

public class Allocation
{
    public string device { get; set; }
    public int pid { get; set; }
    public int? used { get; set; }
    public string Label { get {
        return device + " · " + (!used.HasValue ? "—" :
               used < 1024 ? used + " MiB" : Format.GiB(used.Value) + " GiB");
    } }
}

public class Launch
{
    public int pid { get; set; }
    public string command { get; set; }
    public string cwd { get; set; }
}

public class ProcessInfo : Launch
{
    public string user { get; set; }
    public string kind { get; set; }
    public string name { get; set; }
    public int? inner { get; set; }
    public string container { get; set; }
    public string pwd { get; set; }
    public string launch { get; set; }
    public string exe { get; set; }
    public string warning { get; set; }
    public Launch parent { get; set; }
    public string ContainerName { get { return name ??
        (container == null ? "" : container.Substring(0, Math.Min(12,container.Length))); } }
    public string Scope { get { return Format.Join(" · ", kind, ContainerName,
        inner.HasValue ? "容器 PID " + inner : ""); } }
}

public class Reading
{
    public long time { get; set; }
    public Device[] cards { get; set; }
    public Allocation[] jobs { get; set; }
    public ProcessInfo[] tasks { get; set; }
    public string[] warnings { get; set; }
}

public class Reply : Reading
{
    public int seq { get; set; }
    public string error { get; set; }
    public string fingerprint { get; set; }
    public bool save { get; set; }
    public Node[] nodes { get; set; }
    public Node node { get; set; }
    public Reading sample { get; set; }
}

internal static class Demo
{
    static Node Create(int index, string name, string kind, string model, int size, params int[] loads)
    {
        var cards = new List<Device>();
        var jobs = new List<Allocation>();
        var tasks = new List<ProcessInfo>();
        for (int i = 0; i < loads.Length; i++)
        {
            string id = kind + " " + i;
            int used = (int)Math.Round(size * 1024 * loads[i] / 100.0);
            cards.Add(new Device { id = id, model = model, total = size * 1024, used = used });
            if (loads[i] <= 5) continue;
            int pid = 28410 + index * 100 + i;
            bool dock = i % 2 == 0;
            string cwd = dock ? "/workspace/vision" : "/home/research/image-model";
            string args = "train.py --config configs/large.yaml --batch-size 32 --output-dir './runs/experiment 01'";
            jobs.Add(new Allocation { pid = pid, device = id, used = used - 240 });
            tasks.Add(new ProcessInfo {
                pid = pid, kind = dock ? "Docker" : "宿主机", user = dock ? "root" : "research",
                name = dock ? "vision-worker-" + i : null, inner = dock ? (int?)(120 + i) : null,
                cwd = cwd, pwd = cwd, exe = "/opt/env/bin/python",
                command = "/opt/env/bin/python -u " + args + " --local-rank " + i,
                parent = new Launch { pid = pid - 30, cwd = cwd, command = "torchrun --nproc-per-node=4 " + args }
            });
        }
        return new Node {
            name = name, id = "demo" + index, host = "192.0.2." + (11 + index),
            port = 22, user = "demo", IsDemo = true,
            Data = new Reading { time = DateTimeOffset.UtcNow.ToUnixTimeMilliseconds(),
                cards = cards.ToArray(), jobs = jobs.ToArray(), tasks = tasks.ToArray(), warnings = new string[0] }
        };
    }

    public static List<Node> Examples()
    {
        return new List<Node> {
            Create(0, "训练节点 01", "NPU", "Ascend 950DT", 96, 71,69,72,68,5,5,4,5),
            Create(1, "推理集群 02", "GPU", "NVIDIA H100", 80, 88,91,85,90,54,56,55,52,24,38,30,26,0,0,0,0),
            Create(2, "训练节点 03", "GPU", "NVIDIA A100", 80, 42,49,59,62,70,78,85,92),
            Create(3, "开发节点 01", "NPU", "Ascend 910B", 64, 5,5,5,5,12,22,33,34),
            Create(4, "渲染节点 01", "GPU", "NVIDIA L40S", 48, 81,68,21,0)
        };
    }
}
