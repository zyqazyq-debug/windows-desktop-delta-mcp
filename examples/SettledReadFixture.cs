// Compile with the .NET Framework compiler, System.Windows.Forms.dll,
// System.Drawing.dll and System.Web.Extensions.dll. All observations target
// this application's own form. No mouse, keyboard, network or screen capture.
using System;
using System.Collections.Generic;
using System.Diagnostics;
using System.IO;
using System.Linq;
using System.Runtime.InteropServices;
using System.Text;
using System.Threading;
using System.Web.Script.Serialization;
using System.Windows.Forms;
using Map = System.Collections.Generic.Dictionary<string,object>;

sealed class SettledReadFixture : Form
{
    static readonly JavaScriptSerializer Json = new JavaScriptSerializer();
    readonly Label status = new Label {Left=12, Top=12, Width=280, Text="Empty"};
    readonly Label result = new Label {Left=12, Top=48, Width=280, Text="No result"};
    readonly Label second = new Label {Left=12, Top=84, Width=280, Text="Other"};
    readonly Stopwatch elapsed = new Stopwatch();
    readonly System.Windows.Forms.Timer timer = new System.Windows.Forms.Timer {Interval=20};
    readonly List<object> rows = new List<object>();
    readonly int self = Process.GetCurrentProcess().Id;
    readonly string exe, provider;
    readonly bool settled, headless;
    long handle;
    Process host;
    int serial, pass;
    volatile string phase = "starting";
    string pattern;
    int exit = 2;
    int elements, fixedLabels;
    bool nativeVisible, childVisible;
    string context="not_requested";
    string issue = "";

    [DllImport("user32.dll")] static extern bool IsWindowVisible(IntPtr window);

    protected override bool ShowWithoutActivation { get { return true; } }

    SettledReadFixture(string[] args) {
        exe=Path.GetFullPath(args[0]); provider=args[1]; settled=args[2]!="legacy"; headless=args[2]=="headless";
        Text="Desktop Delta - synthetic asynchronous read";
        Width=340; Height=175; ShowInTaskbar=false;
        Controls.AddRange(new Control[]{status,result,second});
        timer.Tick += (sender, e) => TickFixture();
        Shown += (sender, e) => {
            handle=Handle.ToInt64();
            nativeVisible=IsWindowVisible(Handle);
            childVisible=IsWindowVisible(status.Handle);
            var job = new Thread(RunChecks) {IsBackground=true};
            job.Start();
        };
    }

    void TickFixture() {
        long t=elapsed.ElapsedMilliseconds;
        if ((pattern=="reverted" && t>=220) || (pattern=="blink" && t>=110)) {
            ResetFixture();
        } else if ((pattern=="fast" && t>=260) || (pattern=="slow" && t>=1050)) {
            status.Text="Ready";
            result.Text="Final row";
            timer.Stop();
        } else if ((pattern=="fast" && t>=120) || (pattern=="slow" && t>=900)) {
            status.Text="Ready";
            result.Text="First fragment";
        }
    }

    void ResetFixture() {
        timer.Stop(); elapsed.Reset();
        status.Text="Empty"; result.Text="No result"; second.Text="Other";
    }

    void BeginCase(string kind) {
        pattern=kind;
        if (kind=="ambiguous") {status.Text="Ready"; second.Text="Ready";}
        else if (kind=="blink") status.Text="Ready";
        else if (kind=="stale") result.Text="Unrelated update";
        else if (kind!="unchanged") status.Text="Loading";
        elapsed.Restart(); timer.Start();
    }

    static void Require(bool ok) {if (!ok) throw new InvalidOperationException();}
    static bool Has(Map view, string key, string text) {
        return ((object[])view[key]).Cast<Map>().Any(row => (string)row["text"]==text);
    }

    void Send(object obj) {
        host.StandardInput.WriteLine(Json.Serialize(obj));
        host.StandardInput.Flush();
    }

    Map Request(string method, object parameters) {
        int id=++serial;
        Send(new {jsonrpc="2.0", id=id, method=method, @params=parameters});
        for (int i=0; i<8; ++i) {
            var read=host.StandardOutput.ReadLineAsync();
            if (!read.Wait(45000)) throw new TimeoutException();
            if (read.Result==null) throw new EndOfStreamException();
            var message=(Map)Json.DeserializeObject(read.Result);
            if (!message.ContainsKey("id")) continue;
            Require(Convert.ToInt32(message["id"])==id && message.ContainsKey("result"));
            return (Map)message["result"];
        }
        throw new InvalidDataException();
    }

    Map Call(string name, object arguments) {
        var answer=Request("tools/call",new {name=name, arguments=arguments});
        if (answer.ContainsKey("isError") && (bool)answer["isError"]) {
            string raw=Json.Serialize(answer);
            issue=new[]{"window_process_changed","window_unavailable_or_modal","Access is denied",
                "Invalid window handle","invalid window handle","Cannot find", "not found", "not visible",
                "COMError","ElementNotFoundError","invalid_wait_parameters","context",
                "timed out","No windows","handle","NoneType","not supported","access","error",
                "unknown"}.FirstOrDefault(t=>raw.Contains(t)) ?? "other";
            throw new ApplicationException(name);
        }
        return (Map)answer["structuredContent"];
    }

    void CheckUnavailable(string tool, object args) {
        phase="station_"+tool;
        var reply=Call(tool,args);
        Require((string)reply["status"]=="unavailable" && (string)reply["reason"]=="noninteractive_window_station");
        Require(!(bool)reply["retryable"] && !reply.ContainsKey("windows") && !reply.ContainsKey("view")
                && !reply.ContainsKey("observation_id") && !reply.ContainsKey("elements"));
        if (tool=="wait_for_target") Require(Convert.ToInt32(reply["samples_this_call"])==0);
        ++pass;
    }

    void CheckStation() {
        phase="station";
        if (!headless) {
            var response=Call("desktop_overview",new {context_only=true});
            context=(string)response["status"];
            Require(context=="station_visible" && response.Count==1);
            return;
        }
        // Only run negative tests on our own hidden form in a service session.
        // A station unexpectedly reporting visibility is a test failure.
        CheckUnavailable("desktop_overview", new {context_only=true});
        context="noninteractive_window_station";
        CheckUnavailable("desktop_overview", new {pid=self});
        CheckUnavailable("inspect_window", new {hwnd=handle,pid=self,provider=provider});
        CheckUnavailable("wait_for_target", new {hwnd=handle,pid=self,provider=provider,query="Synthetic"});
        CheckUnavailable("wait_for_owned_window", new {owner_hwnd=handle,pid=self});
        CheckUnavailable("wait_for_foreground_change", new {foreground_hwnd=handle,pid=self});
        phase="expired_version";
        var expired=Call("wait_for_control_change",new {since_version="fixture-expired",settle_ms=200,ready_text="Ready"});
        Require((string)expired["status"]=="resync_required" && !expired.ContainsKey("view"));
        ++pass;
    }

    void Test(string kind) {
        phase="baseline_"+kind;
        Invoke(new Action(()=>{ResetFixture(); if(kind=="stale") status.Text="Ready";}));
        var initial=Call("inspect_window",new {hwnd=handle, pid=self, provider=provider});
        string baseline=(string)initial["version"];
        elements=Convert.ToInt32(initial["matching_count"]);
        fixedLabels=new[]{"Empty","No result","Other","Desktop Delta - synthetic asynchronous read"}.Count(
            label=>Has(initial,"elements",label));
        phase="labels_"+kind;
        Require(Has(initial,"elements",kind=="stale" ? "Ready" : "Empty") && Has(initial,"elements","No result"));
        phase="wait_"+kind;
        int timeout=kind=="fast" || kind=="slow" ? 3800 : 850;
        var args=new Map {{"since_version",baseline},{"timeout_ms",timeout},{"interval_ms",250}};
        if (settled) {
            args["settle_ms"]=200;
            // 220 ms of "Loading" outlasts a 200 ms debounce. Even the
            // reverted case needs the ready condition, not only a quiet UI.
            args["ready_text"]="Ready";
        }
        Invoke(new Action(()=>BeginCase(kind)));
        var duration=Stopwatch.StartNew();
        var waited=Call("wait_for_control_change",args);
        duration.Stop();
        string state=(string)waited["status"];
        var delta=waited.ContainsKey("view") ? (Map)waited["view"] : null;
        bool final=delta!=null && Has(delta,"upserted","Final row");
        bool transient=delta!=null && (Has(delta,"upserted","Loading") || Has(delta,"upserted","First fragment"));
        int bytes=Encoding.UTF8.GetByteCount(Json.Serialize(waited));
        string reason=waited.ContainsKey("reason") ? (string)waited["reason"] : "";
        int samples=waited.ContainsKey("samples_this_call") ? Convert.ToInt32(waited["samples_this_call"]) : 0;
        rows.Add(new {scenario=kind,status=state,reason=reason,final=final,transient=transient,
                      elapsed_ms=duration.ElapsedMilliseconds,bytes=bytes,samples=samples});
        phase="check_"+kind;
        if (delta!=null) Require((string)delta["base_version"]==baseline);
        if (settled) {
            if (kind=="slow" || kind=="fast") {
                Require(state=="changed" && final && !transient && samples>=2);
                var found=Call("find_controls",new {observation_id=delta["observation_id"],query="Final row",exact=true});
                Require(Convert.ToInt32(found["matching_count"])==1);
            } else {
                Require(state=="timeout" && !final && delta==null);
                if(kind=="blink" || kind=="reverted") Require(reason=="reverted" || reason=="unchanged");
                else if(kind=="stale") Require(reason=="ready_target_not_rearmed");
                else if(kind=="pending") Require(reason=="ready_target_missing");
                else if(kind=="ambiguous") Require(reason=="ambiguous_ready_target");
                else Require(reason=="unchanged");
            }
        } else Require(state==(kind=="unchanged" ? "timeout" : "changed"));
        ++pass;
    }

    void RunChecks() {
        string failure="";
        try {
            phase="launch";
            var start=new ProcessStartInfo(exe,"--mcp --read-only") {
                UseShellExecute=false,CreateNoWindow=true,RedirectStandardInput=true,
                RedirectStandardOutput=true,RedirectStandardError=true,
                StandardOutputEncoding=Encoding.UTF8,StandardErrorEncoding=Encoding.UTF8
            };
            host=Process.Start(start);
            host.ErrorDataReceived+=(sender,e)=>{};
            host.BeginErrorReadLine();
            phase="initialize";
            Request("initialize",new {protocolVersion="2025-06-18",capabilities=new {},
                                      clientInfo=new {name="delta-fixture",version="1.0"}});
            Send(new {jsonrpc="2.0",method="notifications/initialized"});
            var tools=((object[])Request("tools/list",new {})["tools"]).Cast<Map>().ToList();
            phase="protocol";
            Require(!tools.Any(t=>(string)t["name"]=="act"));
            var wait=tools.Single(t=>(string)t["name"]=="wait_for_control_change");
            var parameters=(Map)((Map)wait["inputSchema"])["properties"];
            if (settled) {
                Require(parameters.ContainsKey("settle_ms") && parameters.ContainsKey("ready_text"));
                var overview=tools.Single(t=>(string)t["name"]=="desktop_overview");
                Require(((Map)((Map)overview["inputSchema"])["properties"]).ContainsKey("context_only"));
                CheckStation();
            }
            if(!headless) {
                foreach(string name in new[]{"slow","fast","reverted","blink","ambiguous","pending","stale","unchanged"})
                    Test(name);
            }
            phase="stop"; exit=0;
        } catch (Exception ex) {
            failure=ex.GetType().Name;
        } finally {
            if (host!=null) {
                try {
                    host.StandardInput.Close();
                    if (!host.WaitForExit(24000)) {host.Kill();exit=3;}
                    else if (host.ExitCode!=0) exit=3;
                } catch {exit=3;}
                host.Dispose();
            }
            Console.WriteLine(Json.Serialize(new {synthetic=true,provider=provider,settled=settled,
                user_interactive=Environment.UserInteractive,session=Process.GetCurrentProcess().SessionId,
                checks=pass,phase=phase,failure=failure,issue=issue,elements=elements,
                context=context,visible=nativeVisible,childVisible=childVisible,
                labels=fixedLabels,rows=rows,ok=exit==0}));
            if (!headless) BeginInvoke(new Action(()=>{timer.Stop();Close();}));
        }
    }

    [STAThread]
    static int Main(string[] args) {
        if (args.Length!=3 || !File.Exists(args[0]) || !new[]{"win32","uia"}.Contains(args[1])
            || !new[]{"legacy","settled","headless"}.Contains(args[2])) return 2;
        try {
            if (args[2]=="headless" && Environment.UserInteractive) return 5;
            using(var app=new SettledReadFixture(args)) {
                if(app.headless){
                    app.handle=app.Handle.ToInt64();
                    app.RunChecks();
                } else Application.Run(app);
                return app.exit;
            }
        } catch (Exception e) {
            Console.WriteLine(Json.Serialize(new {ok=false,phase="form",failure=e.GetType().Name}));
            return 4;
        }
    }
}
