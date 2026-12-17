// Synthetic WinForms order query. "upgrade" loads invoice commands after the query
// is verified; "upgraded" starts with both groups already visible.
using System;
using System.Drawing;
using System.IO;
using System.Threading;
using System.Windows.Forms;

class UpgradeFixture : Form
{
    const string Detail = "\u8be6\u60c5";
    readonly string folder;
    readonly string mode;
    readonly string orderNumber;
    readonly TextBox query = new TextBox();
    readonly TextBox result = new TextBox();
    readonly EventWaitHandle ask, reply, load;
    readonly System.Windows.Forms.Timer timer = new System.Windows.Forms.Timer();
    bool armed, changing, loaded;

    UpgradeFixture(string folder, string mode, string gate)
    {
        this.folder = folder;
        this.mode = mode;
        orderNumber = mode != "upgrade" && gate.StartsWith("SYNTHETIC-ORDER-", StringComparison.Ordinal)
            ? gate : "SYNTHETIC-ORDER-17";
        if (mode == "upgrade") {
            ask = EventWaitHandle.OpenExisting(gate + "-ask");
            reply = EventWaitHandle.OpenExisting(gate + "-reply");
            load = EventWaitHandle.OpenExisting(gate + "-load");
        }
        Text = "Desktop Delta synthetic order search";
        ClientSize = new Size(490, 210);
        StartPosition = FormStartPosition.CenterScreen;
        query.Name = "orderFilter";
        query.AccessibleName = "Order filter";
        query.SetBounds(15, 15, 225, 30);
        result.Name = "orderResult";
        result.AccessibleName = "Selected order";
        result.ReadOnly = true;
        result.SetBounds(15, 164, 450, 30);
        Controls.AddRange(new Control[] {query, result});
        AddCommands("Order actions", "orderActions", "orderDetails", 15, "order-detail");
        if (mode == "upgraded") LoadInvoiceCommands();
        if (mode == "unknown") {
            var preview = new CheckBox {Name="shippingPreview", Text="Shipping preview"};
            preview.SetBounds(260, 60, 175, 30);
            Controls.Add(preview);
        }
        query.TextChanged += delegate {
            if (query.Text.Length > 0) {
                Record("query");
                armed = true;
            }
        };
        timer.Interval = 60;
        timer.Tick += delegate { CheckUpgrade(); };
        Shown += delegate {
            timer.Start();
            File.WriteAllText(Path.Combine(folder, "ready.tmp"), Handle.ToInt64().ToString());
            File.Move(Path.Combine(folder, "ready.tmp"), Path.Combine(folder, "ready"));
        };
        FormClosed += delegate {
            timer.Dispose();
            if (ask != null) { ask.Close(); reply.Close(); load.Close(); }
        };
    }

    void Record(string eventName)
    {
        File.AppendAllText(Path.Combine(folder, "events.txt"), eventName + "\n");
    }

    void AddCommands(string title, string groupName, string buttonName, int left, string eventName)
    {
        var group = new GroupBox {Text=title, AccessibleName=title, Name=groupName};
        group.SetBounds(left, 54, 215, 95);
        var button = new Button {Name=buttonName, AccessibleName=Detail, Text=Detail};
        button.SetBounds(18, 30, 120, 42);
        button.Click += delegate {
            Record(eventName);
            result.Text = eventName == "order-detail" ? orderNumber : "SYNTHETIC-INVOICE-19";
        };
        group.Controls.Add(button);
        Controls.Add(group);
    }

    void LoadInvoiceCommands()
    {
        loaded = true;
        AddCommands("Invoice actions", "invoiceActions", "invoiceDetails", 255, "invoice-detail");
        Record("upgrade-visible");
    }

    void CheckUpgrade()
    {
        if (mode != "upgrade" || !armed || loaded || changing) return;
        changing = true;
        try {
            // The independent test client checks the public receipt on a read-only
            // MCP connection. This fixes the rollout boundary without guessing a delay.
            ask.Set();
            if (reply.WaitOne(2500) && load.WaitOne(0)) LoadInvoiceCommands();
        } finally {
            changing = false;
        }
    }

    protected override void WndProc(ref Message m)
    {
        if (m.Msg == 0x003D) CheckUpgrade();  // WM_GETOBJECT, before accessibility enumerates.
        base.WndProc(ref m);
    }

    [STAThread]
    static void Main(string[] args)
    {
        Application.EnableVisualStyles();
        Application.SetCompatibleTextRenderingDefault(false);
        Application.Run(new UpgradeFixture(args[0], args[1], args[2]));
    }
}
