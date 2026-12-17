// Synthetic, read-only order browser. The detail window reflects the currently selected row.
using System;
using System.Drawing;
using System.IO;
using System.Windows.Forms;

class DetailsFixture : Form
{
    readonly ListBox orders = new ListBox();
    readonly ToolStrip toolbar = new ToolStrip();
    readonly ToolStripButton detailsButton = new ToolStripButton("Details");
    readonly string folder;

    DetailsFixture(string folder, string sample, bool hidden)
    {
        this.folder = folder;
        Text = "Desktop Delta synthetic orders";
        ClientSize = new Size(470, 200);
        StartPosition = FormStartPosition.CenterScreen;
        TopMost = true;
        var orderMenu = new MenuItem("&Order");
        orderMenu.MenuItems.Add(new MenuItem("&Details", ShowDetails));
        Menu = new MainMenu(new MenuItem[] {orderMenu});

        toolbar.Name = "ordersToolbar";
        toolbar.AccessibleName = "Order navigation";
        detailsButton.Name = "detailsButton";
        detailsButton.DisplayStyle = ToolStripItemDisplayStyle.Text;
        detailsButton.Click += ShowDetails;
        toolbar.Items.Add(detailsButton);
        Controls.Add(toolbar);
        toolbar.Visible = !hidden;

        orders.Name = "orders";
        orders.AccessibleName = "Order list";
        orders.SetBounds(18, 50, 205, 115);
        orders.Items.AddRange(new string[] {sample + "-01", sample + "-02"});
        orders.SelectedIndex = 0;
        Controls.Add(orders);
        Shown += delegate {
            var row = orders.GetItemRectangle(1);
            var second = orders.PointToScreen(new Point(row.Left+12, row.Top+row.Height/2));
            File.WriteAllText(Path.Combine(folder, "second-row"), String.Join(",",second.X,second.Y));
            var r = detailsButton.Bounds;
            var p = toolbar.PointToScreen(new Point(r.Left+r.Width/2, r.Top+r.Height/2));
            File.WriteAllText(Path.Combine(folder, "ready.tmp"), String.Join(",",
                Handle.ToInt64(),toolbar.Handle.ToInt64(),p.X,p.Y));
            File.Move(Path.Combine(folder, "ready.tmp"),Path.Combine(folder, "ready"));
        };
    }

    void ShowDetails(object sender, EventArgs args)
    {
        if (orders.SelectedItem == null) return;
        File.AppendAllText(Path.Combine(folder, "routes"), sender is MenuItem ? "menu\n" : "toolbar\n");
        using (var dialog = new Form()) {
            dialog.Text = "Order details";
            dialog.StartPosition = FormStartPosition.CenterParent;
            dialog.ClientSize = new Size(365, 130);
            var label = new Label {Text="Order number", Left=14, Top=15, AutoSize=true};
            var number = new TextBox {Name="orderNumber", AccessibleName="Order number",
                ReadOnly=true, Text=orders.SelectedItem.ToString(), Width=325, Left=14, Top=38};
            var close = new Button {Text="Close", Name="closeDetails", Left=260, Top=78,
                DialogResult=DialogResult.Cancel};
            dialog.CancelButton = close;
            dialog.Controls.AddRange(new Control[] {label,number,close});
            dialog.ShowDialog(this);
        }
    }

    [STAThread]
    static void Main(string[] args)
    {
        Application.EnableVisualStyles();
        Application.SetCompatibleTextRenderingDefault(false);
        Application.Run(new DetailsFixture(args[0],args[1],args.Length>2 && args[2]=="hidden"));
    }
}
