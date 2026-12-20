// Cliente Windows x86 local de la estacion 78. No ejecuta instrucciones recibidas.
using System;
using System.Text;
using System.IO;
using System.Net;
using System.Collections.Generic;
using System.Data.Odbc;
using System.Security.Cryptography;
using System.Security.Cryptography.Pkcs;
using System.Security.Cryptography.X509Certificates;
using System.Threading;
using System.Web.Script.Serialization;
using Microsoft.Win32;
using Row = System.Collections.Generic.Dictionary<string,object>;

static class Lector78 {
    const string Share=@"\\192.168.2.2\sgadatos\VER13_PRUEBAS\";
    const string HereName="SGA-Odoo-Pruebas";
    const string Pin="FB91A2A2757A838ED7316C3A09551BD355978B99";
    static string Here=Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.LocalApplicationData),HereName);
    static string step;
    static UTF8Encoding utf=new UTF8Encoding(false);
    static JavaScriptSerializer json=new JavaScriptSerializer();
    static string Key() {
        step="certificate";
        var store=new X509Store(StoreName.My,StoreLocation.CurrentUser);
        store.Open(OpenFlags.ReadOnly);
        try {
            var certs=store.Certificates.Find(X509FindType.FindByThumbprint,Pin,false);
            if(certs.Count!=1 || !certs[0].HasPrivateKey || certs[0].NotAfter<=DateTime.Now) throw new InvalidDataException();
            var envelope=new EnvelopedCms();
            var text=File.ReadAllText(Path.Combine(Here,"lector78.cms")).Replace("-----BEGIN CMS-----","").Replace("-----END CMS-----","");
            envelope.Decode(Convert.FromBase64String(text));
            envelope.Decrypt(certs);
            string key=utf.GetString(envelope.ContentInfo.Content);
            if(!System.Text.RegularExpressions.Regex.IsMatch(key,@"\A[a-f0-9]{60}\z")) throw new InvalidDataException();
            return key;
        } finally { store.Close(); }
    }
    static List<Row> Rows(OdbcConnection c,string sql) {
        if(!sql.StartsWith("SELECT ") || sql.Contains(";")) throw new InvalidDataException();
        var result=new List<Row>();
        using(var q=new OdbcCommand(sql,c)){
            q.CommandTimeout=6;
            using(var r=q.ExecuteReader()) while(r.Read()) {
                var x=new Row();
                for(int i=0;i<r.FieldCount;i++) x.Add(r.GetName(i),r.IsDBNull(i)? null:r.GetValue(i));
                result.Add(x);
            }
        }
        return result;
    }
    static Row Read(string key,bool account) {
        var name=account?"MySQLServirepservSGAContaData":"MySQLServirepservSGAData";
        var db=account?"pruebas_sgacontadata":"pruebas_sgadata";
        const string path=@"SOFTWARE\ODBC\ODBC.INI\";
        step="dsn";
        using(var user=Registry.CurrentUser.OpenSubKey(path+name))
        using(var sys=Registry.LocalMachine.OpenSubKey(path+name))
        using(var list=Registry.LocalMachine.OpenSubKey(path+"ODBC Data Sources")) {
            if(user!=null || sys==null || list==null || (string)list.GetValue(name)!="MySQL ODBC 5.2 ANSI Driver" ||
               (string)sys.GetValue("SERVER")!="192.168.2.2" || Convert.ToString(sys.GetValue("PORT"))!="3306" ||
               (string)sys.GetValue("DATABASE")!=db || sys.GetValue("INITSTMT")!=null || sys.GetValue("SOCKET")!=null ||
               sys.GetValue("NAMED_PIPE")!=null) throw new InvalidDataException();
        }
        step="connect_"+db;
        using(var c=new OdbcConnection("DSN="+name+";SERVER=192.168.2.2;PORT=3306;DATABASE="+db+
                  ";UID=odbc78test;PWD="+key+";MULTI_STATEMENTS=0;AUTO_RECONNECT=0;")) {
            c.Open();
            step="identity";
            var who=Rows(c,"SELECT DATABASE() AS db, CURRENT_USER() AS who")[0];
            if((string)who["db"]!=db || (string)who["who"]!="odbc78test@192.168.2.78") throw new InvalidDataException();
            step="read_only";
            using(var start=new OdbcCommand("START TRANSACTION WITH CONSISTENT SNAPSHOT",c)) start.ExecuteNonQuery();
            try {
                if(account) return Rows(c,"SELECT DATABASE() AS db, COUNT(*) AS centros FROM centroscosto")[0];
                var obs=new Row{{"db",db}};
                var queries=new Dictionary<string,string>{
                    {"seq","SELECT Pedido,Recibo,Factura,Cobro,Pago,NotaVenta,NotaCompra FROM pgconsecutivos WHERE Llave=0"},
                    {"items","SELECT Articulo,Clasificacion,CantDisponible,CantFacturada,CantPedida FROM artsservs WHERE Articulo IN (272,1749) ORDER BY Articulo"},
                    {"customers","SELECT Cliente,TipoCredito,MontoDeuda FROM clientes WHERE Cliente IN ('T261A','T261B','T26OD') ORDER BY Cliente"},
                    {"sales","SELECT Cliente,Factura,PedidoCliente,MontoTotal,MontoCancelado,Impresiones,FechaVenta IS NOT NULL AS vendida,Anulada+0 AS anulada FROM facturas WHERE Cliente IN ('T261A','T261B','T26OD') ORDER BY Factura LIMIT 20"},
                    {"receipts","SELECT Cliente,Cobro,MontoTotal,FechaImpresion IS NOT NULL AS impreso FROM cobros WHERE Cliente IN ('T261A','T261B','T26OD') ORDER BY Cobro LIMIT 20"},
                    {"orders","SELECT p.Pedido,d.Articulo,d.CantPedida,d.CantRecibida,d.UltCostoCotizado,p.Procesado+0 AS procesado FROM pedidos p JOIN pedidosarticulos d USING(Pedido) WHERE p.Proveedor='ZQ1' ORDER BY p.Pedido LIMIT 20"},
                    {"bills","SELECT Factura,Monto,MontoCancelado,MontoPagosPend,Monto-MontoCancelado+MontoNotas-Retencion AS saldo FROM cuentaspagardet WHERE Acreedor='ZQ1' ORDER BY Factura LIMIT 20"},
                    {"payments","SELECT Pago,Monto,Aplicado+0 AS aplicado,Transfer+0 AS transferencia FROM pagos WHERE Acreedor='ZQ1' ORDER BY Pago LIMIT 20"},
                };
                foreach(var q in queries) {step=q.Key; obs[step]=Rows(c,q.Value);}
                if(((List<Row>)obs["seq"]).Count!=1 || ((List<Row>)obs["items"]).Count!=2) throw new InvalidDataException();
                return obs;
            } finally {using(var end=new OdbcCommand("ROLLBACK",c)) end.ExecuteNonQuery();}
        }
    }
    static byte[] Seal(byte[] plain) {
        step="recipient";
        var raw=File.ReadAllBytes(Path.Combine(Here,"mirror78.cer"));
        using(var sha=SHA256.Create()) {
            if(BitConverter.ToString(sha.ComputeHash(raw)).Replace("-","")!=
               "09A89224AA826737774EF8C2793DB7C185AFE63F857BE48DABA557814F8573AF")
                throw new InvalidDataException();
        }
        var recipient=new X509Certificate2(raw);
        if(recipient.HasPrivateKey || recipient.NotBefore>DateTime.Now || recipient.NotAfter<=DateTime.Now)
            throw new InvalidDataException();
        step="encrypt";
        var cms=new EnvelopedCms(new ContentInfo(plain),
                                new AlgorithmIdentifier(new Oid("2.16.840.1.101.3.4.1.42")));
        cms.Encrypt(new CmsRecipient(recipient));
        return cms.Encode();
    }
    static string Challenge(string key,string name) {
        step="challenge";
        if(!System.Text.RegularExpressions.Regex.IsMatch(name,@"\Aread78-[a-f0-9]{32}\.txt\z")) return null;
        var path=Path.Combine(Share,"avisos78",name);
        string raw;
        try {
            using(var file=File.OpenRead(path)) {
                if(file.Length!=119) return null;
                using(var reader=new StreamReader(file,utf)) raw=reader.ReadToEnd();
            }
        } catch(FileNotFoundException) {return null;}
        if(!System.Text.RegularExpressions.Regex.IsMatch(raw,@"\AERP78-READ\.[0-9]{10}\.[0-9a-f]{32}\.[0-9a-f]{64}\z")) return null;
        var fields=raw.Split('.');
        if(Math.Abs((DateTime.UtcNow-new DateTime(1970,1,1)).TotalSeconds-long.Parse(fields[1]))>15) return null;
        using(var mac=new HMACSHA256(utf.GetBytes(key))) {
            var expected=BitConverter.ToString(mac.ComputeHash(utf.GetBytes(raw.Substring(0,54)))).Replace("-","").ToLowerInvariant();
            int diff=0;
            for(int i=0;i<expected.Length;i++) diff|=expected[i]^fields[3][i];
            if(diff!=0) return null;
        }
        return name=="read78-"+fields[2]+".txt"?fields[2]:null;
    }
    static void Publish(bool check,string challenge,string key) {
        step="station";
        if(IntPtr.Size!=4 || Array.IndexOf(Dns.GetHostAddresses(Dns.GetHostName()),IPAddress.Parse("192.168.2.78"))<0)
            throw new InvalidDataException();
        var payload=new {schema=1, challenge=challenge, station="192.168.2.78", bits=32, utc=(long)(DateTime.UtcNow-new DateTime(1970,1,1)).TotalSeconds,
                          account=Read(key,true),commercial=Read(key,false)};
        step="publish";
        byte[] data=Seal(utf.GetBytes(json.Serialize(payload)));
        step="publish";
        using(var mac=new HMACSHA256(utf.GetBytes(key))) {
            var msg=new {data=Convert.ToBase64String(data),mac=Convert.ToBase64String(mac.ComputeHash(data))};
            string target=Share+(check?"odbc78-check.json":"odbc78.json"), temp=target+"."+Guid.NewGuid().ToString()+".tmp";
            File.WriteAllText(temp,json.Serialize(msg),utf);
            if(File.Exists(target)) File.Replace(temp,target,null); else File.Move(temp,target);
        }
    }
    static int Main(string[] args) {
        if(args.Length==1 && args[0]=="--check") {
            try { Publish(true,"check",Key()); Console.WriteLine("CHECK OK"); return 0; }
            catch(Exception e) { Console.WriteLine("CHECK BLOCKED "+step+" "+e.GetType().Name); return 1; }
        }
        if(args.Length!=0) return 2;
        using(var mutex=new Mutex(false,@"Local\SGA-Odoo-Lector78")) {
            try { if(!mutex.WaitOne(0)) return 2; } catch(AbandonedMutexException) {}
            string last=null;
            try {
                while(true) {
                    try {
                        var key=Key();
                        using(var signal=new AutoResetEvent(false))
                        using(var watcher=new FileSystemWatcher(Path.Combine(Share,"avisos78"))) {
                            bool lost=false;
                            var pending=new System.Collections.Concurrent.ConcurrentQueue<string>();
                            Action<string> add=(name)=>{
                                if(name!=null && name.StartsWith("read78-") && pending.Count<128){
                                    pending.Enqueue(name); signal.Set();
                                }
                            };
                            watcher.Renamed+=(s,e)=>add(e.Name);
                            watcher.Created+=(s,e)=>add(e.Name);
                            watcher.Changed+=(s,e)=>add(e.Name);
                            watcher.Error+=(s,e)=>{ lost=true;signal.Set(); };
                            watcher.EnableRaisingEvents=true;
                            foreach(string file in Directory.EnumerateFiles(watcher.Path,"read78-*.txt"))
                                add(Path.GetFileName(file));
                            while(!lost) {
                                string name;
                                if(!pending.TryDequeue(out name)) {signal.WaitOne(); continue;}
                                string id=Challenge(key,name);
                                if(id!=null && id!=last) {
                                    Publish(false,id,key);
                                    last=id;
                                    File.WriteAllText(Path.Combine(Here,"status.txt"),DateTime.UtcNow.ToString("s")+"Z OK EVENT",utf);
                                }
                            }
                        }
                    } catch(Exception e) {
                        File.WriteAllText(Path.Combine(Here,"status.txt"),DateTime.UtcNow.ToString("s")+"Z BLOCKED "+step+" "+e.GetType().Name,utf);
                        Thread.Sleep(1500); // reconnect after a fault only
                    }
                }
            } finally {mutex.ReleaseMutex();}
        }
    }
}
