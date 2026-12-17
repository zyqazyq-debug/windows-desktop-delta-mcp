// A standalone WinForms test application with an OS menu, a toolbar and a real file picker.
using System;
using System.Drawing;
using System.IO;
using System.Windows.Forms;

class MapFixture : Form
{
    readonly string folder;
    readonly string sample;
    readonly ToolStrip toolbar = new ToolStrip();
    readonly ToolStripButton saveButton = new ToolStripButton("Save As");
    readonly string mode;

    MapFixture(string folder, string sample, string mode)
    {
        this.folder = folder;
        this.sample = sample;
        this.mode = mode;
        Text = "Desktop Delta map test " + sample;
        StartPosition = FormStartPosition.CenterScreen;
        ClientSize = new Size(480, 180);
        TopMost = true;
        MenuItem file = new MenuItem("&File");
        file.MenuItems.Add(new MenuItem("Save &As", OpenSave));
        Menu = new MainMenu(new MenuItem[] { file });
        toolbar.Name = "editorToolbar";
        toolbar.AccessibleName = "Editor toolbar";
        saveButton.Name = "saveAsButton";
        saveButton.DisplayStyle = ToolStripItemDisplayStyle.Text;
        saveButton.Click += OpenSave;
        toolbar.Items.Add(saveButton);
        Controls.Add(toolbar);
        toolbar.Visible = !mode.Contains("hidden");
        if (mode.StartsWith("recipe")) {
            for (int i=0; i<2; i++) {
                var duplicate = new Button { Text="Review", Name="review"+i, Left=20+i*110, Top=75 };
                duplicate.Click += delegate { File.AppendAllText(Path.Combine(folder, "review-count"), "1\n"); };
                Controls.Add(duplicate);
            }
        }
        Shown += delegate {
            var r = saveButton.Bounds;
            var p = toolbar.PointToScreen(new Point(r.Left+r.Width/2,r.Top+r.Height/2));
            File.WriteAllText(Path.Combine(folder, "ready.tmp"), String.Join(",",
                Handle.ToInt64(), toolbar.Handle.ToInt64(), p.X, p.Y));
            File.Move(Path.Combine(folder, "ready.tmp"), Path.Combine(folder, "ready"));
        };
    }

    void OpenSave(object sender, EventArgs e)
    {
        if (mode.StartsWith("recipe")) {
            string route = sender is MenuItem ? "menu" : "toolbar";
            File.AppendAllText(Path.Combine(folder, "routes"), route + "\n");
        }
        if (mode.Contains("slow")) {
            var delay = new Timer { Interval = 950 };
            delay.Tick += delegate {
                delay.Stop();
                delay.Dispose();
                ShowSave();
            };
            delay.Start();
        } else {
            ShowSave();
        }
    }

    void ShowSave()
    {
        if (mode.StartsWith("recipe"))
            File.AppendAllText(Path.Combine(folder, "open-count"), "1\n");
        using (var dialog = new SaveFileDialog()) {
            dialog.AutoUpgradeEnabled = false;
            dialog.RestoreDirectory = true;
            dialog.OverwritePrompt = true;
            dialog.InitialDirectory = folder;
            dialog.FileName = sample + ".txt";
            dialog.Filter = "Text files|*.txt";
            dialog.Title = "Desktop Delta synthetic Save As";
            if (dialog.ShowDialog(this) == DialogResult.OK && mode.StartsWith("recipe")) {
                string dest = Path.GetFullPath(dialog.FileName);
                if (!String.Equals(Path.GetDirectoryName(dest), Path.GetFullPath(folder), StringComparison.OrdinalIgnoreCase))
                    return;
                File.AppendAllText(Path.Combine(folder, "save-count"), "1\n");
                if (mode.Contains("delay")) {
                    var wait = new Timer { Interval=100 };
                    wait.Tick += delegate {
                        if (File.Exists(Path.Combine(folder,"finish-save"))) {
                            wait.Stop();
                            WriteOutput(dest);
                            wait.Dispose();
                        }
                    };
                    wait.Start();
                } else {
                    WriteOutput(dest);
                }
            }
        }
    }

    void WriteOutput(string dest)
    {
        File.WriteAllText(dest, "Verified desktop recipe");
        File.AppendAllText(Path.Combine(folder, "write-count"), "1\n");
    }

    [STAThread]
    static void Main(string[] args)
    {
        Application.EnableVisualStyles();
        Application.SetCompatibleTextRenderingDefault(false);
        Application.Run(new MapFixture(args[0], args[1], args.Length > 2 ? args[2] : "map"));
    }
}
