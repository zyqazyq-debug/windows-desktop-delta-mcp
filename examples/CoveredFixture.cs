// Owned by run_background_demo.py. Each process creates one synthetic test
// window. A separate opaque, topmost form covers the entire target.
using System;
using System.IO;
using System.Runtime.InteropServices;
using System.Text;
#if WPF
using System.Windows;
using System.Windows.Automation;
using System.Windows.Controls;
using System.Windows.Interop;
#else
using System.Drawing;
using System.Windows.Forms;
#endif

public static class CoveredApp {
    [DllImport("user32.dll")] static extern bool SetProcessDPIAware();
    static string root;
    static void Record(string name, string value) {
        File.AppendAllText(Path.Combine(root,name),value+"\n");
    }
#if !WPF
    // A genuine Win32 EDIT / BUTTON pair with its own parent notification handler.
    sealed class NativeForm : Form {
        [DllImport("user32.dll", CharSet=CharSet.Unicode)] static extern IntPtr CreateWindowEx(
            int ex, string kind, string name, int flags, int x, int y, int width, int height,
            IntPtr parent, IntPtr id, IntPtr instance, IntPtr state);
        [DllImport("user32.dll", CharSet=CharSet.Unicode)] static extern int GetWindowText(
            IntPtr handle, StringBuilder buffer, int size);
        [DllImport("user32.dll", CharSet=CharSet.Unicode)] static extern bool SetWindowText(
            IntPtr handle, string value);
        IntPtr field, button, result;
        IntPtr Add(string kind,string value,int top,int id) {
            return CreateWindowEx(0,kind,value,0x50000000,20,top,285,28,Handle,
                                  (IntPtr)id,IntPtr.Zero,IntPtr.Zero);
        }
        protected override void OnLoad(EventArgs e) {
            base.OnLoad(e);
            field=Add("EDIT","Before",12,51);
            button=Add("BUTTON","Apply",60,52);
            result=Add("STATIC","Waiting",114,53);
        }
        protected override void WndProc(ref Message m) {
            if (m.Msg==0x111 && m.WParam.ToInt64()==52 && m.LParam==button && button!=IntPtr.Zero) {
                var buffer=new StringBuilder(256);
                GetWindowText(field,buffer,buffer.Capacity);
                SetWindowText(result,"Applied "+buffer);
                Record("clicks",buffer.ToString());
            }
            base.WndProc(ref m);
        }
    }
#endif
    [STAThread]
    public static void Main(string[] args) {
        if(args.Length!=2) return;
        SetProcessDPIAware();
        root=args[0];
#if WPF
        var app = new Application();
        var w = new Window {Title="Sample WPF",Width=370,Height=210,Left=120,Top=115,
            ShowInTaskbar=false,ShowActivated=false,WindowStartupLocation=WindowStartupLocation.Manual};
        var stack = new StackPanel {Margin=new Thickness(16)};
        var field = new TextBox {Text="Before",Height=32};
        var button = new Button {Content="Apply",Height=38};
        var output = new TextBlock {Text="Waiting"};
        AutomationProperties.SetAutomationId(field,"value");
        AutomationProperties.SetAutomationId(button,"apply");
        button.Click += (s,e)=>{output.Text="Applied "+field.Text; Record("clicks",field.Text);};
        stack.Children.Add(field); stack.Children.Add(button); stack.Children.Add(output);
        w.Content=stack;
        w.Activated+=(s,e)=>Record("activation","wpf");
        w.ContentRendered+=(s,e)=>File.WriteAllText(Path.Combine(root,"target"),new WindowInteropHelper(w).Handle.ToInt64().ToString());
        app.Run(w);
#else
        Application.EnableVisualStyles();
        bool cover=args[1]=="cover";
        bool native=args[1]=="native";
        var w = native ? new NativeForm() : new Form();
        w.Text=cover?"Opaque overlay":native?"Sample native controls":"Sample WinForms";
        w.ShowInTaskbar=false;
        w.AutoScaleMode=AutoScaleMode.None;
        w.StartPosition=FormStartPosition.Manual;
        if (cover) {
            w.FormBorderStyle=FormBorderStyle.None;
            w.Bounds=new Rectangle(15,15,1000,720);
            w.TopMost=true;
            w.BackColor=Color.DarkSlateGray;
        } else if (native) {
            w.Bounds=new Rectangle(120,115,370,210);
            w.Activated+=(s,e)=>Record("activation","native");
        } else {
            w.Bounds=new Rectangle(120,115,370,210);
            var field=new TextBox {Name="value",Text="Before",Left=20,Top=16,Width=282};
            var button=new Button {Name="apply", Text="Apply",Left=20,Top=62,Width=180,Height=34};
            var output=new Label {Text="Waiting",Left=20,Top=118,Width=300};
            button.Click+=(s,e)=>{output.Text="Applied "+field.Text; Record("clicks",field.Text);};
            w.Controls.AddRange(new Control[]{field,button,output});
            w.Activated+=(s,e)=>Record("activation","winforms");
        }
        w.Shown+=(s,e)=>File.WriteAllText(Path.Combine(root,cover?"cover":"target"),w.Handle.ToInt64().ToString());
        Application.Run(w);
#endif
    }
}
