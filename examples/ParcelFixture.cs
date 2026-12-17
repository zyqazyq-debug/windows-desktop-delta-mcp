// Synthetic WinForms application for run_parcel_demo.py. No network, clipboard or global input.
// The application renders only its own client area and logs every accepted button click.
using System;
using System.Collections.Generic;
using System.Drawing;
using System.Drawing.Drawing2D;
using System.Drawing.Imaging;
using System.Drawing.Text;
using System.IO;
using System.Runtime.InteropServices;
using System.Text;
using System.Web.Script.Serialization;
using System.Windows.Forms;

public sealed class ParcelDesk : Form {
    [DllImport("user32.dll")] static extern bool SetProcessDPIAware();
    static readonly JavaScriptSerializer Json = new JavaScriptSerializer();
    static readonly Encoding Utf8 = new UTF8Encoding(false);
    readonly string folder, order;
    readonly bool changed;
    readonly Panel page = new Panel();
    int serial, view;
    readonly Timer demo = new Timer { Interval = 20 };

    static Color C(string code) { return ColorTranslator.FromHtml("#" + code); }
    static void TextAt(Graphics g, string text, int x, int y, int size, string color, bool bold = false) {
        using (var font = new Font(bold ? "Segoe UI Semibold" : "Segoe UI", size, GraphicsUnit.Pixel))
        using (var brush = new SolidBrush(C(color))) {
            g.DrawString(text, font, brush, x, y, StringFormat.GenericTypographic);
        }
    }
    static void Fill(Graphics g, string color, int x, int y, int w, int h) {
        using (var brush = new SolidBrush(C(color))) g.FillRectangle(brush, x, y, w, h);
    }
    static void Dot(Graphics g, string color, int x, int y, int r) {
        using (var b = new SolidBrush(C(color))) g.FillEllipse(b, x-r, y-r, 2*r, 2*r);
    }

    void DrawPage(object sender, PaintEventArgs e) {
        Graphics g = e.Graphics;
        g.SmoothingMode = SmoothingMode.AntiAlias;
        g.TextRenderingHint = TextRenderingHint.AntiAliasGridFit;
        g.Clear(C("F2F5F8"));
        Fill(g, "14283B", 0, 0, 960, 76);
        using (var pen = new Pen(C("77E6CA"), 3)) {
            var corners = new [] { new Point(38,29), new Point(56,20), new Point(74,29),
                new Point(74,48), new Point(56,57), new Point(38,48) };
            g.DrawPolygon(pen, corners);
            g.DrawLines(pen, new [] { corners[0],new Point(56,38),corners[2] });
            g.DrawLine(pen,56,38,56,57);
        }
        TextAt(g,"Parcel Desk",92,20,26,"F9FEFF",true);
        TextAt(g,"Sample workspace",745,24,19,"AFBFCD");
        TextAt(g,new[]{"Orders","Order details","Shipment tracking"}[view],40,104,38,"14283B",true);
        TextAt(g,"#PD-" + order,746,114,25,"36556B",true);
        Fill(g,"DDE6EC",40,186,880,300);
        Fill(g,"FFFFFF",41,187,878,298);
        if(view < 2) {
            string[] fields = view==0 ? new[]{"REFERENCE","CONTENTS","SHIPPING"} :
                new[]{"ORDER","SERVICE","DESTINATION"};
            string[] data = view==0 ? new[]{"PD-"+order,"Desk lamp","In transit"} :
                new[]{"PD-"+order,"Priority","Lakeside"};
            for(int i=0;i<3;i++) {
                int x=72+290*i;
                TextAt(g,fields[i],x,220,17,"647B8C",true);
                if(i==2 && view==0) Dot(g,"008771",x+8,287,7);
                TextAt(g,data[i],x+(i==2&&view==0 ? 26:0),263,30,
                       i==2&&view==0 ? "007461" : "152D40",true);
            }
            Fill(g,"E5EBF1",72,345,814,2);
            TextAt(g, changed ? "Two versions available" : (view==0 ? "1 order selected" : "Shipment linked"),
                   72,393,21,"506B7E");
        } else {
            string[] labels={"Packed","In transit","Delivered"};
            Fill(g,"007864",169,255,310,6);
            Fill(g,"D5E0E8",479,255,310,6);
            for(int i=0;i<3;i++) {
                int x=169+310*i;
                Dot(g,i<2 ? "007864" : "D5E0E8",x,258,i==1?19:13);
                Dot(g,"FFFFFF",x,258,6);
                TextAt(g,labels[i],x-(i==0?42:54),296,23,i<2?"106A5A":"657D91",true);
            }
            Fill(g,"E5EBF1",72,356,814,2);
            TextAt(g,"Latest scan    /    Lakeside distribution hub",72,395,20,"36556B");
        }
    }

    void AddAction(string id, string caption, int x, bool alt) {
        var b = new Button { Name=id, Text=caption, AccessibleName=caption, Bounds=new Rectangle(x,380,236,60),
            FlatStyle=FlatStyle.Flat, UseVisualStyleBackColor=false, TabStop=false,
            BackColor=C(alt ? "DFEEED":"007864"), ForeColor=C(alt ? "115952":"FFFFFF"),
            Font=new Font("Segoe UI Semibold",22,GraphicsUnit.Pixel) };
        b.FlatAppearance.BorderSize=0;
        // The inactive desktop may have font smoothing disabled. Keep the
        // real button caption and its UIA name, and paint that same text.
        b.Paint+=(s,e)=>{
            e.Graphics.Clear(b.BackColor);
            e.Graphics.TextRenderingHint=TextRenderingHint.AntiAliasGridFit;
            using(var brush=new SolidBrush(b.ForeColor))
            using(var fmt=new StringFormat {Alignment=StringAlignment.Center, LineAlignment=StringAlignment.Center})
                e.Graphics.DrawString(b.Text,b.Font,brush,b.ClientRectangle,fmt);
        };
        b.Click += (s,e) => {
            File.AppendAllText(Path.Combine(folder,"clicks.txt"),id+"\n",Utf8);
            Open((view+1)%3, id);
        };
        page.Controls.Add(b);
    }

    void Open(int next, string via) {
        demo.Stop();
        ++serial;
        view=next;
        page.SuspendLayout();
        while(page.Controls.Count>0) page.Controls[0].Dispose();
        AddAction(new[]{"openOrder","trackParcel","backToList"}[view],
            new[]{"Open order","Track parcel","Back to orders"}[view],648,false);
        if (changed && view==0) AddAction("openArchive","Open order",386,true);
        page.ResumeLayout(true);
        page.Refresh();
        BeginInvoke(new Action(() => {
            var commands=new List<object>();
            foreach(Button b in page.Controls) {
                var point=b.PointToScreen(new Point(b.Width/2,b.Height/2));
                commands.Add(new { id=b.Name,label=b.Text,x=point.X,y=point.Y });
            }
            using (var image=new Bitmap(page.Width,page.Height)) {
                page.DrawToBitmap(image,page.ClientRectangle);
                image.Save(Path.Combine(folder,"frame-"+serial+".png"),ImageFormat.Png);
            }
            var state=new { idx=serial, page=new[]{"list","details","tracking"}[view],
                order=order, via=via, hwnd=Handle.ToInt64(), commands=commands };
            File.AppendAllText(Path.Combine(folder,"views.jsonl"),Json.Serialize(state)+"\n",Utf8);
            if (order=="1042") demo.Start(); // simulated operator in the observation phase only
        }));
    }

    ParcelDesk(string path) {
        folder=path;
        var cfg=Json.Deserialize<Dictionary<string,object>>(File.ReadAllText(Path.Combine(path,"spec.json")));
        var pages=(Dictionary<string,object>)cfg["pages"];
        order=(string)((Dictionary<string,object>)pages["list"])["title"];
        changed=order=="9000";
        Text="Parcel Desk";
        StartPosition=FormStartPosition.Manual;
        Location=new Point(25,25);
        ClientSize=new Size(960,528);
        ShowInTaskbar=false;
        AutoScaleMode=AutoScaleMode.None;
        FormBorderStyle=FormBorderStyle.FixedToolWindow;
        page.Dock=DockStyle.Fill;
        page.Paint+=DrawPage;
        Controls.Add(page);
        demo.Tick+=(s,e)=>{
            string file=Path.Combine(folder,"step-"+serial);
            if (!File.Exists(file)) return;
            demo.Stop();
            string command=File.ReadAllText(file);
            foreach(Button b in page.Controls) {
                if (b.Name==command) { b.PerformClick(); return; }
            }
        };
        Shown+=(s,e)=>Open(0,"start");
    }
    [STAThread]
    public static void Main(string[] args) {
        if (args.Length!=1) return;
        SetProcessDPIAware();
        try {
            Application.EnableVisualStyles();
            Application.Run(new ParcelDesk(args[0]));
        } catch(Exception error) {
            File.WriteAllText(Path.Combine(args[0],"failure.txt"),error.GetType().Name,Utf8);
            Environment.ExitCode=2;
        }
    }
}
