// Synthetic WPF pages for exercising UI Automation without global keyboard or pointer input.
// .NET Framework 4.x. The log contains event names only.
using System;
using System.Windows;
using System.Windows.Automation;
using System.Windows.Controls;
using System.Windows.Interop;
using System.Windows.Threading;
using System.IO;

class QueryFixture
{
    static string folder, mode;
    static Window window;
    static TextBox filter;
    static readonly string reference = "SYNTH-0027";

    static T Tag<T>(T control, string id) where T : FrameworkElement
    {
        AutomationProperties.SetAutomationId(control, id);
        return control;
    }
    static void Log(string text) { File.AppendAllText(Path.Combine(folder, "events.txt"), text + "\n"); }
    static Button Command(string id, string name, Action run)
    {
        var b = Tag(new Button { Content = name, MinHeight = 28, Margin = new Thickness(2) }, id);
        b.Click += (sender, e) => run();
        return b;
    }
    static TextBox Value(string id, string value)
    {
        return Tag(new TextBox { Text=value, IsReadOnly=true, Margin=new Thickness(2) }, id);
    }
    static TextBlock Caption(string id, string value)
    {
        return Tag(new TextBlock { Text=value, Margin=new Thickness(2) }, id);
    }
    static GroupBox Box(string id, string title, UIElement content)
    {
        return Tag(new GroupBox { Header=title, Content=content, Margin=new Thickness(2) }, id);
    }
    static void Later(int delay, Action run)
    {
        var timer = new DispatcherTimer { Interval=TimeSpan.FromMilliseconds(delay) };
        timer.Tick += (sender,e) => { timer.Stop(); run(); };
        timer.Start();
    }
    static void Detail(string number)
    {
        var panel = new StackPanel();
        panel.Children.Add(Caption("ready", "Ready"));
        if (mode == "ambiguous") panel.Children.Add(Caption("conflict", "Duplicate status"));
        panel.Children.Add(Value("record", number));
        panel.Children.Add(Value("amount", "125.40"));
        panel.Children.Add(Value("units", "7"));
        panel.Children.Add(Value("due", "2026-12-31"));
        panel.Children.Add(Tag(new CheckBox { Content="Approved", IsChecked=true }, "approved"));
        var region = Tag(new ComboBox(), "region");
        region.Items.Add("North"); region.Items.Add("West"); region.SelectedIndex=1;
        panel.Children.Add(region);
        panel.Children.Add(Tag(new PasswordBox { Password="DO-NOT-RETURN" }, "protectedField"));
        window.Content = panel;
    }
    static GroupBox Row(string number, bool upgraded)
    {
        var panel = new StackPanel();
        panel.Children.Add(Value("number", number));
        var order = Command("details", "Details", () => {
            Log(number == reference ? "correct" : "wrong");
            Detail(mode == "mismatch" ? "NOT-THE-REQUEST" : number);
        });
        panel.Children.Add(upgraded ? (UIElement)Box("orders","Order actions",order) : order);
        if (upgraded)
            panel.Children.Add(Box("invoices","Invoice actions",Command("details","Details",() => Log("invoice"))));
        return Box("row", "Result", panel);
    }
    static void Present(string result)
    {
        var panel = new StackPanel();
        switch (result) {
            case "rich":
                var doc = new System.Windows.Documents.FlowDocument();
                for (int n = 0; n < 36; n++) {
                    string text = "Paragraph " + n.ToString("00") +
                        " \u00b7 \u5408\u6210\u6587\u672c \u00b7 Fran\u00e7ais \u00b7 \u0420\u0443\u0441\u0441\u043a\u0438\u0439";
                    doc.Blocks.Add(new System.Windows.Documents.Paragraph(new System.Windows.Documents.Bold(
                        new System.Windows.Documents.Run(text))));
                }
                panel.Children.Add(Tag(new RichTextBox(doc) { IsReadOnly=true, Height=360,
                    VerticalScrollBarVisibility=ScrollBarVisibility.Auto }, "report"));
                panel.Children.Add(Command("below", "Review report", () => Log("unwanted")));
                break;
            case "classic": case "current": case "future":
                panel.Children.Add(Box("orders", "Order actions", Command("details", "Details", () => {
                    Log("correct"); Detail(reference);
                })));
                if (result != "classic")
                    panel.Children.Add(Box("billing", "Billing actions",
                        Command("details", "Details", () => Log("invoice"))));
                if (result == "future")
                    panel.Children.Add(Command("notRegistered", "Preview", () => Log("unknown-action")));
                break;
            case "one": case "late": case "ambiguous":
                Detail(reference);
                return;
            case "stale":
                Detail("DIFFERENT-ORDER");
                return;
            case "empty":
                panel.Children.Add(Caption("empty","No results"));
                panel.Children.Add(Command("back", "Back", Home));
                break;
            case "multi": case "upgraded": case "duplicate": case "mismatch":
                bool newer = result == "upgraded";
                panel.Children.Add(Row(result == "duplicate" ? reference : "SYNTH-0019", newer));
                panel.Children.Add(Row(reference, newer));
                break;
            case "prompt":
                panel.Children.Add(Box("notice", "Search notice", Command("ack", "Dismiss", () => {
                    Log("dismiss"); Detail(reference);
                })));
                break;
            case "loading": case "interrupt":
                panel.Children.Add(Command("loading","Loading...", () => Log("bad-loading")));
                break;
            case "unknown":
                panel.Children.Add(Command("unlisted", "Something changed", () => Log("unknown-action")));
                break;
            default: throw new ArgumentException("unknown case");
        }
        window.Content=panel;
    }
    static void Home()
    {
        var panel = new StackPanel();
        panel.Children.Add(Caption("label", "Order search"));
        filter = Tag(new TextBox { Margin=new Thickness(2) }, "filter");
        panel.Children.Add(filter);
        panel.Children.Add(Command("query", "Search", () => {
            Log("query");
            if (filter.Text != "SYNTH-QUERY") { Log("bad-input"); return; }
            Present("loading");
            if (mode != "interrupt" && mode != "loading")
                Later(mode == "late" || mode == "slowMulti" ? 1550 : 130,
                      () => Present(mode == "slowMulti" ? "multi" : mode));
        }));
        window.Content = panel;
    }
    [STAThread]
    static void Main(string[] args)
    {
        folder=args[0]; mode=args[1];
        try {
            window = new Window {
                Title="Desktop Delta synthetic lookup", Width=530, Height=620,
                ShowActivated=false, ShowInTaskbar=false
            };
            if (mode.StartsWith("preview-")) Present(mode.Substring(8));
            else Home();
            window.ContentRendered += (sender,e) => {
                string path = Path.Combine(folder,"ready");
                if (File.Exists(path)) return;
                File.WriteAllText(path+".tmp", new WindowInteropHelper(window).Handle.ToInt64().ToString());
                File.Move(path+".tmp", path);
            };
            new Application().Run(window);
        } catch (Exception exc) {
            File.WriteAllText(Path.Combine(folder,"failure.txt"), exc.GetType().FullName);
            Environment.ExitCode = 2;
        }
    }
}
