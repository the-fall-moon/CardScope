using System;
using System.Collections.Generic;
using System.Diagnostics;
using System.IO;
using System.IO.Compression;
using System.Reflection;
using System.Text;
using System.Threading.Tasks;
using System.Web.Script.Serialization;

// The window owns a private child process. No sockets, shell or system Python.
internal sealed partial class Collector : IDisposable
{
    internal static Stream Resource(string name)
    {
        var stream = Assembly.GetExecutingAssembly().GetManifestResourceStream(name);
        if (stream == null) throw new InvalidDataException(name);
        return stream;
    }

    readonly JavaScriptSerializer json = new JavaScriptSerializer { MaxJsonLength = 32 * 1024 * 1024 };
    readonly Dictionary<int, TaskCompletionSource<Reply>> pending =
        new Dictionary<int, TaskCompletionSource<Reply>>();
    readonly string folder = Path.Combine(Path.GetTempPath(), "CardScope-" + Guid.NewGuid().ToString("N"));
    Task extraction;
    Process process;
    int next;
    bool closed;
    bool failed;
    public event Action Disconnected;

    // An optional local build can supply a profile without storing one in the release.
    partial void LocalProfile(ref string profile);

    public async Task Start(bool temporary)
    {
        string profile = null;
        extraction = Task.Run(() => {
            if (!temporary) LocalProfile(ref profile);
            using (var source = Resource("runtime.zip"))
            using (var archive = new ZipArchive(source, ZipArchiveMode.Read))
                archive.ExtractToDirectory(folder);
        });
        await extraction;
        if (closed) return;
        var start = new ProcessStartInfo {
            FileName = Path.Combine(folder, "python", "pythonw.exe"),
            Arguments = "-I -B -u -X utf8 app.py" + (temporary ? " --temporary" : "") +
                        (profile == null ? "" : " --profile-stdin"),
            WorkingDirectory = folder,
            UseShellExecute = false, CreateNoWindow = true,
            WindowStyle = ProcessWindowStyle.Hidden,
            RedirectStandardInput = true, RedirectStandardOutput = true,
            RedirectStandardError = true, StandardOutputEncoding = Encoding.UTF8
        };
        process = Process.Start(start);
        process.BeginErrorReadLine();
        if (profile != null) Write(profile);
        ReadReplies();
    }

    void Write(string text)
    {
        var bytes = Encoding.UTF8.GetBytes(text + "\n");
        try
        {
            Stream pipe = process.StandardInput.BaseStream;
            pipe.Write(bytes, 0, bytes.Length);
            pipe.Flush();
        }
        finally { Array.Clear(bytes, 0, bytes.Length); }
    }

    public Task<Reply> Request(string op, object args = null)
    {
        if (closed || failed || process == null)
            return Task.FromResult(new Reply { error = "采集程序已退出" });
        int seq = ++next;
        var result = new TaskCompletionSource<Reply>(TaskCreationOptions.RunContinuationsAsynchronously);
        pending.Add(seq, result);
        try { Write(json.Serialize(new { seq, op, args = args ?? new object() })); }
        catch (IOException) { Failed(); }
        return result.Task;
    }

    async void ReadReplies()
    {
        try
        {
            while (!closed)
            {
                string line = await process.StandardOutput.ReadLineAsync();
                if (line == null || closed) break;
                var reply = json.Deserialize<Reply>(line);
                TaskCompletionSource<Reply> request;
                if (pending.TryGetValue(reply.seq, out request))
                {
                    pending.Remove(reply.seq);
                    request.SetResult(reply);
                }
            }
        }
        catch (IOException) { }
        catch (ArgumentException) { }
        catch (InvalidOperationException) { }
        finally { Failed(); }
    }

    void Failed()
    {
        if (closed || failed) return;
        failed = true;
        foreach (var task in pending.Values)
            task.TrySetResult(new Reply { error = "本地采集程序未响应，请重新打开应用" });
        pending.Clear();
        if (Disconnected != null) Disconnected();
    }

    public void Dispose()
    {
        if (closed) return;
        closed = true;
        if (process != null)
        {
            try { process.StandardInput.Close(); } catch (IOException) { }
            if (!process.WaitForExit(1500))
            {
                try { process.Kill(); } catch (InvalidOperationException) { }
                process.WaitForExit(1000);
            }
            process.Dispose();
        }
        // A user can close the window while its runtime is still being extracted.
        if (extraction != null && !extraction.IsCompleted)
        {
            try { extraction.Wait(); } catch (AggregateException) { }
        }
        // folder is unique to this launch. The DPAPI store lives elsewhere.
        try { if (Directory.Exists(folder)) Directory.Delete(folder, true); }
        catch (IOException) { }
        catch (UnauthorizedAccessException) { }
    }
}
