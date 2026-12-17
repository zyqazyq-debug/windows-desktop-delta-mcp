// Synthetic front ends used exclusively by run_learning_benchmark.py. The recorder never reads this log.
using System;
using System.Collections.Generic;
using System.IO;
using System.Text;
using System.Threading;
using System.Web.Script.Serialization;
using System.Runtime.InteropServices;
#if WPF
using System.Windows;
using System.Windows.Controls;
using System.Windows.Automation;
using System.Windows.Interop;
using System.Windows.Threading;
#else
using System.Windows.Forms;
using System.Drawing;
#endif

public sealed class Command {
    public string id, label, destination;
}

public sealed class View {
    public string title, after;
    public string backgroundVia, backgroundTo;
    public bool modal, edit;
    public int delay, backgroundDelay;
    public Command[] buttons;
}

public sealed class Definition {
    public string name;
    public int x, y;
    public Dictionary<string,View> pages;
}

public static class LearningFixture {
    [DllImport("user32.dll")] static extern bool SetProcessDPIAware();
    static readonly JavaScriptSerializer Json = new JavaScriptSerializer();
    static Definition definition;
    static string folder;
    static int serial;
    static readonly Dictionary<string,int> visits = new Dictionary<string,int>();

    static string Caption(string page, Command command) {
        return command.label.Replace("{n}", visits[page].ToString());
    }
    static void Visit(string page) {
        if (!visits.ContainsKey(page)) visits[page]=0;
        visits[page]++;
    }
    static void Log(string page, string via, long hwnd, List<object> targets) {
        string line = Json.Serialize(new { idx=++serial, ms=DateTime.UtcNow.Ticks/10000, page=page,
                                           via=via, hwnd=hwnd, commands=targets });
        File.AppendAllText(Path.Combine(folder,"views.jsonl"),line+"\n",new UTF8Encoding(false));
    }
    static void ReportClick(string page, string route) {
        File.AppendAllText(Path.Combine(folder,"clicks.txt"),page+" "+route+"\n",new UTF8Encoding(false));
    }
#if REPLAY
    // Only the isolated, synthetic harness compiles this path. A timer on the UI thread
    // activates a real fixture button without issuing any system-wide mouse or keyboard input.
    static void Arm(string page, List<Button> controls) {
        string step=Path.Combine(folder,"step-"+serial);
#if WPF
        var pulse=new DispatcherTimer {Interval=TimeSpan.FromMilliseconds(15)};
#else
        var pulse=new System.Windows.Forms.Timer {Interval=15};
#endif
        pulse.Tick+=(s,e)=>{
            if(!File.Exists(step)) return;
            pulse.Stop();
            string command=File.ReadAllText(step);
            for(int k=0;k<controls.Count;k++) if(definition.pages[page].buttons[k].id==command) {
#if WPF
                controls[k].RaiseEvent(new RoutedEventArgs(Button.ClickEvent));
#else
                controls[k].PerformClick();
#endif
                return;
            }
        };
        pulse.Start();
    }
#endif
    static object Location(Command c, string caption, int x, int y) {
        return new { id=c.id,label=caption,x=x,y=y };
    }

#if WPF
    static Window Top(bool modal) {
        return new Window { Width=420, Height=405, Title=definition.name, ShowInTaskbar=false,
            WindowStartupLocation=WindowStartupLocation.Manual,
            Left=definition.x+(modal?40:0), Top=definition.y+(modal?20:0) };
    }

    static void Paint(Window win, string page, string via) {
        Visit(page);
        var def=definition.pages[page];
        var controls=new List<Button>();
        var box=new StackPanel { Margin=new Thickness(20) };
        box.Children.Add(new TextBlock { Text=def.title, FontSize=22, Margin=new Thickness(0,0,0,14) });
        if (def.edit) {
            var edit=new TextBox { Height=26, Text="SYNTH-INPUT-4819" };
            AutomationProperties.SetAutomationId(edit,"searchBox");
            AutomationProperties.SetName(edit,"Search query");
            box.Children.Add(edit);
            var secret=new PasswordBox { Height=24, Password="SYNTH-PRIVATE-9271" };
            AutomationProperties.SetAutomationId(secret,"secretInput");
            box.Children.Add(secret);
        }
        foreach(var c in def.buttons) {
            var command=c;
            var button=new Button { Content=Caption(page,command), Height=34, Margin=new Thickness(0,3,0,3) };
            AutomationProperties.SetAutomationId(button,c.id);
            button.Click+=(s,e)=> {
                ReportClick(page,command.id);
                if(command.destination=="@back") { win.Close(); return; }
                if(definition.pages[command.destination].modal) {
                    var child=Top(true);
                    child.Owner=win;
                    Paint(child,command.destination,command.id);
                    child.ShowDialog();
                    Write(win,page,"@back",controls);
                } else Paint(win,command.destination,command.id);
            };
            controls.Add(button);
            box.Children.Add(button);
        }
        win.Content=box;
        win.Dispatcher.BeginInvoke(new Action(()=>{
            if(win.Content!=box || !win.IsVisible) return;
            win.UpdateLayout();
            Write(win,page,via,controls);
            if(def.delay>0) {
                var timer=new DispatcherTimer { Interval=TimeSpan.FromMilliseconds(def.delay) };
                timer.Tick+=(s,e)=>{timer.Stop(); if(win.IsVisible && win.Content==box) Paint(win,def.after,"@timer");};
                timer.Start();
            }
        }),DispatcherPriority.ApplicationIdle);
    }
    static void Write(Window win,string page,string via,List<Button> controls) {
        var list=new List<object>();
        for(int i=0;i<controls.Count;i++) {
            var b=controls[i];
            var at=b.PointToScreen(new Point(b.ActualWidth/2,b.ActualHeight/2));
            list.Add(Location(definition.pages[page].buttons[i],b.Content.ToString(),(int)at.X,(int)at.Y));
        }
        Log(page,via,new WindowInteropHelper(win).Handle.ToInt64(),list);
#if REPLAY
        Arm(page,controls);
#endif
    }
#else
    static Form Top(bool modal) {
        return new Form { Width=410,Height=410,Text=definition.name,ShowInTaskbar=false,
            StartPosition=FormStartPosition.Manual,
            Left=definition.x+(modal?40:0),Top=definition.y+(modal?20:0) };
    }
    static void Paint(Form win,string page,string via) {
        Visit(page);
        var def=definition.pages[page];
        var controls=new List<Button>();
        var box=new Panel { Dock=DockStyle.Fill };
        box.Controls.Add(new Label { Text=def.title, Left=20,Top=15,Width=350,Height=27,
                                      Font=new Font("Segoe UI",14f) });
        int y=52;
        if(def.edit) {
            box.Controls.Add(new TextBox { Left=20, Top=y, Width=320, Name="searchBox",
                AccessibleName="Search query", Text="SYNTH-INPUT-4819" });
            box.Controls.Add(new TextBox { Left=20, Top=y+26, Width=320, Name="secretInput",
                PasswordChar='*', Text="SYNTH-PRIVATE-9271" });
            y+=56;
        }
        foreach(var c in def.buttons) {
            var command=c;
            var button=new Button { Text=Caption(page,command), Name=c.id, Left=20, Top=y, Width=330, Height=34 };
            y+=40;
            button.Click+=(s,e)=> {
                ReportClick(page,command.id);
                if(command.destination=="@back") {win.Close();return;}
                if(definition.pages[command.destination].modal) {
                    using (var child=Top(true)) {
                        child.Shown+=(s2,e2)=>Paint(child,command.destination,command.id);
                        child.ShowDialog(win);
                    }
                    Write(win,page,"@back",controls);
                } else Paint(win,command.destination,command.id);
            };
            controls.Add(button);
            box.Controls.Add(button);
        }
        Control old=win.Controls.Count==0?null:win.Controls[0];
        win.SuspendLayout();
        if(old!=null) win.Controls.Remove(old);
        win.Controls.Add(box);
        win.ResumeLayout(true);
        if(old!=null) old.Dispose();
        win.BeginInvoke(new Action(()=>{
            if(win.IsDisposed || box.IsDisposed) return;
            Write(win,page,via,controls);
            if(def.backgroundDelay>0 && via==def.backgroundVia) {
                var refresh=new System.Windows.Forms.Timer { Interval=def.backgroundDelay };
                refresh.Tick+=(s,e)=>{
                    refresh.Stop();
                    if(!win.IsDisposed && !box.IsDisposed) Paint(win,def.backgroundTo,"@background");
                };
                refresh.Start();
            }
            if(def.delay>0) {
                var timer=new System.Windows.Forms.Timer { Interval=def.delay };
                timer.Tick+=(s,e)=>{timer.Stop();timer.Dispose(); if(!win.IsDisposed && !box.IsDisposed) Paint(win,def.after,"@timer");};
                timer.Start();
            }
        }));
    }
    static void Write(Form win,string page,string via,List<Button> controls) {
        var list=new List<object>();
        for(int i=0;i<controls.Count;i++) {
            var b=controls[i];
            var at=b.PointToScreen(new Point(b.Width/2,b.Height/2));
            list.Add(Location(definition.pages[page].buttons[i],b.Text,at.X,at.Y));
        }
        Log(page,via,win.Handle.ToInt64(),list);
#if REPLAY
        Arm(page,controls);
#endif
    }
#endif

    [STAThread]
    static void Main(string[] args) {
        SetProcessDPIAware();
        folder=args[0];
        try {
            definition=Json.Deserialize<Definition>(File.ReadAllText(Path.Combine(folder,"spec.json"), Encoding.UTF8));
#if WPF
            var main=Top(false);
            Paint(main,"home","@start");
            new Application().Run(main);
#else
            Application.EnableVisualStyles();
            var main=Top(false);
            main.Shown+=(s,e)=>Paint(main,"home","@start");
            Application.Run(main);
#endif
        } catch(Exception exc) {
            File.WriteAllText(Path.Combine(folder,"failure.txt"),exc.GetType().FullName);
            Environment.ExitCode=2;
        }
    }
}
