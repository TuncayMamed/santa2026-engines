// vsa_isa: instance-sequence SA scheduler with reverse-liveness incremental scoring
// argv: secs seed [registers]; stdin: id limit ns starts.. nt targets.. nv vals..
#include <algorithm>
#include <cmath>
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <ctime>
#include <iostream>
#include <sstream>
#include <string>
#include <vector>
#include <unordered_map>
#include <functional>
using namespace std;
typedef unsigned long long u64;
typedef unsigned __int128 u128;
static inline double now(){return (double)clock()/CLOCKS_PER_SEC;}
static u64 X;
static inline u64 rn(){X^=X<<13;X^=X>>7;X^=X<<17;return X*0x2545F4914F6CDD1DULL;}
static inline int ri(int n){return (int)(((u128)rn()*(unsigned)n)>>64);}
static inline double ru(){return (rn()>>11)*0x1p-53;}
struct Rec{char op;short a,b;};
struct Inst{short v,a,b;char op;};

static const int WORDS=6;
static const int MAXV=WORDS*64;
static const int MAXL=520;
struct LiveSet{u64 w[WORDS];};
static inline void lzero(LiveSet&s){for(int i=0;i<WORDS;i++)s.w[i]=0;}
static inline void lkill(LiveSet&s,int x){s.w[x>>6]&=~(1ULL<<(x&63));}
static inline void lgen(LiveSet&s,int x){s.w[x>>6]|=1ULL<<(x&63);}
static inline bool ltest(const LiveSet&s,int x){return (s.w[x>>6]>>(x&63))&1ULL;}
static inline int lcount(const LiveSet&s){
  int r=0;
  for(int i=0;i<WORDS;i++)r+=__builtin_popcountll(s.w[i]);
  return r;
}
static inline bool leq(const LiveSet&a,const LiveSet&b){
  u64 z=0;for(int i=0;i<WORDS;i++)z|=a.w[i]^b.w[i];return z==0;
}

int main(int argc,char**argv){
  double secs=argc>1?atof(argv[1]):12.0;
  int seed=argc>2?atoi(argv[2]):1;
  int REG=argc>3?atoi(argv[3]):48;
  X=(u64)seed*0x9E3779B97F4A7C15ULL|1;
  string line;
  while(getline(cin,line)){
    istringstream in(line);string id;u64 Llim;int ns,nt,nv;
    if(!(in>>id>>Llim>>ns))continue;
    vector<u64> S(ns);for(auto&x:S)in>>x;
    in>>nt;vector<u64> G(nt);for(auto&x:G)in>>x;
    in>>nv;vector<u64> V(nv);for(auto&x:V)in>>x;
    int nk=0;if(!(in>>nk))nk=0;
    // Values are a candidate pool, not required outputs: only target ancestors matter.
    // Prune dead submission leftovers using order-respecting recipes before building the working set.
    {
      int on=ns+nv;vector<u64> av(on);
      for(int i=0;i<ns;i++)av[i]=S[i];
      for(int i=0;i<nv;i++)av[ns+i]=V[i];
      unordered_map<u64,int> aix;
      for(int i=0;i<on;i++)if(!aix.count(av[i]))aix[av[i]]=i;
      vector<vector<Rec>> AR(on);
      auto put0=[&](u64 z,char op,int a,int b){
        auto it=aix.find(z);
        if(it!=aix.end()&&it->second>=ns&&it->second!=a&&it->second!=b)AR[it->second].push_back({op,(short)a,(short)b});
      };
      for(int i=0;i<on;i++)for(int j=i;j<on;j++){
        u64 a=av[i],b=av[j];
        if(a+b<=Llim)put0(a+b,'+',i,j);
        if((u128)a*b<=Llim)put0(a*b,'*',i,j);
        int p=i,q=j;if(a<b)swap(a,b),swap(p,q);
        if(a>b)put0(a-b,'-',p,q);
        if(a%b==0)put0(a/b,'/',p,q);
      }
      vector<int> ar(on,-1);
      for(int u=ns;u<on;u++){
        for(int j=0;j<(int)AR[u].size();j++)if(AR[u][j].a<u&&AR[u][j].b<u){ar[u]=j;break;}
        if(ar[u]<0&&!AR[u].empty())ar[u]=0;
      }
      vector<char> seen(on,0),keep(nv,0);vector<int> st;
      int missing=0;
      for(u64 g:G){auto it=aix.find(g);if(it==aix.end())missing++;else st.push_back(it->second);}
      while(!st.empty()){
        int x=st.back();st.pop_back();
        if(seen[x])continue;seen[x]=1;
        if(x>=ns){
          keep[x-ns]=1;
          if(ar[x]>=0){Rec&r=AR[x][ar[x]];st.push_back(r.a);st.push_back(r.b);}
        }
      }
      bool okc=missing==0;
      for(int u=ns;u<on&&okc;u++)if(seen[u]&&ar[u]>=0){
        Rec&r=AR[u][ar[u]];
        if((r.a>=ns&&!seen[r.a])||(r.b>=ns&&!seen[r.b]))okc=false;
      }
      if(okc){
        vector<u64> pv;
        for(int i=0;i<nv;i++)if(keep[i])pv.push_back(V[i]);
        // Accept the subset only if targets are still forward-derivable inside it. The first
        // backward closure can otherwise be cyclic (input values are sorted, not topological).
        bool deriv=false;
        if(!pv.empty()&&(int)pv.size()<nv){
          vector<char> sub(on,0),der(on,0);
          for(int i=0;i<nv;i++)if(keep[i])sub[ns+i]=1;
          for(int i=0;i<ns;i++)der[i]=1;
          bool ch=true;
          while(ch){
            ch=false;
            for(int u=ns;u<on;u++)if(sub[u]&&!der[u]){
              for(int j=0;j<(int)AR[u].size();j++){
                Rec&r=AR[u][j];
                if(der[r.a]&&der[r.b]&&(r.a<ns||sub[r.a])&&(r.b<ns||sub[r.b])){der[u]=1;ch=true;break;}
              }
            }
          }
          deriv=true;
          for(u64 g:G){auto it=aix.find(g);if(it==aix.end()||!der[it->second])deriv=false;}
        }
        if(deriv){V=pv;nv=(int)V.size();}
      }
    }
    int s0=ns,n=ns+nv,m=nv;
    if(n>=MAXV){printf("F %s 0 9997 0.00\n",id.c_str());fflush(stdout);continue;}
    unordered_map<u64,int> ix;
    vector<u64> val(n);
    for(int i=0;i<ns;i++){val[i]=S[i];ix[S[i]]=i;}
    for(int j=0;j<nv;j++){val[ns+j]=V[j];ix[V[j]]=ns+j;}
    vector<vector<Rec>> R(n);
    auto put=[&](u64 z,char op,int a,int b){
      auto it=ix.find(z);
      if(it!=ix.end()&&it->second>=s0&&it->second!=a&&it->second!=b)
        R[it->second].push_back({op,(short)a,(short)b});
    };
    for(int i=0;i<n;i++)for(int j=i;j<n;j++){
      u64 a=val[i],b=val[j];
      if(a+b<=Llim)put(a+b,'+',i,j);
      if((u128)a*b<=Llim)put(a*b,'*',i,j);
      int p=i,q=j;if(a<b)swap(a,b),swap(p,q);
      if(a>b)put(a-b,'-',p,q);
      if(a%b==0)put(a/b,'/',p,q);
    }
    vector<char> isTarget(n,0);
    for(u64 g:G){auto it=ix.find(g);if(it!=ix.end())isTarget[it->second]=1;}
    bool norec=false;
    for(int u=s0;u<n;u++)if(R[u].empty())norec=true;
    if(norec){printf("F %s 0 9999 0.00\n",id.c_str());fflush(stdout);continue;}
    double t0=now();

    // ---------- warm start: reference-style order anneal, then recompute-aware emission ----------
    vector<int> ord(m),pos(n,-1),rc(n,0),last(n),bo,br;
    int bestpk=9999;long long bestcost=(1LL<<60);bool orderok=false;
    auto warmEval=[&](int&pk)->long{
      // Exact fixed-order execution demand: live-in count plus result, minus one when a dying
      // operand register can be overwritten. (The old interval evaluator was endpoint-conservative.)
      for(int i=0;i<n;i++)last[i]=-1;
      for(int t=0;t<m;t++){Rec&r=R[ord[t]][rc[ord[t]]];last[r.a]=t;last[r.b]=t;}
      static int df[1024];memset(df,0,sizeof(int)*(m+2));
      for(int i=0;i<s0;i++)if(last[i]>=0){df[0]++;df[last[i]+1]--;}
      for(int t=0;t<m;t++){
        int u=ord[t],lu=last[u];
        if(lu>t){df[t+1]++;df[lu+1]--;}
      }
      long cost=0;int cur=0;pk=0;
      for(int t=0;t<m;t++){
        cur+=df[t];
        Rec&r=R[ord[t]][rc[ord[t]]];
        bool dies=(last[r.a]==t)||(last[r.b]==t);
        int d=cur+1-(dies?1:0);
        if(d>pk)pk=d;
        int o=d-(REG-2);if(o>0)cost+=(long)o*o;
      }
      return cost;
    };
    double warmfrac=0.30;if(getenv("ISAWARM"))warmfrac=atof(getenv("ISAWARM"));
    double randw=8.0;if(getenv("ISARW"))randw=atof(getenv("ISARW"));
    double targetb=0.0;if(getenv("ISATB"))targetb=atof(getenv("ISATB"));
    double warmsecs=max(0.05,secs*warmfrac),warmEnd=t0+warmsecs;
    for(int rs=0;!orderok&&(rs==0||now()<warmEnd);rs++){
      vector<char> got(n,0);for(int i=0;i<s0;i++){got[i]=1;pos[i]=-1;}
      int k=0;bool bad=false;vector<double> pr(n);for(auto&x:pr)x=ru();
      bool hint=nk>0&&rs%3!=2;vector<double> hv(n,1e9);
      if(hint){
        double z=rs?ru()*6:0;for(int i=0;i<nk&&i<nv;i++)hv[ix[V[i]]]=i+z*ru();
        for(int g=0;g<6;g++)for(int u=s0;u<n;u++)if(hv[u]<1e9)for(Rec&r:R[u])for(int o:{(int)r.a,(int)r.b})
          if(o>=s0&&hv[o]>=1e8){double h=hv[u]-.5;if(hv[o]==1e9||-h<hv[o]-1e8)hv[o]=1e8-h;}
        for(auto&x:hv)if(x>=1e8-1e6&&x<1e9)x=1e8-x;
      }
      while(k<m){
        int bu=-1,bk=0;double bs=-1e9;
        for(int u=s0;u<n;u++)if(!got[u])for(int j=0;j<(int)R[u].size();j++){
          Rec&r=R[u][j];
          if(got[r.a]&&got[r.b]){
            double q=min(pos[r.a],pos[r.b])+0.5*max(pos[r.a],pos[r.b]);
            double sc=hint?-hv[u]*1e4+q:q+randw*pr[u]+(isTarget[u]?targetb:0);
            if(sc>bs){bs=sc;bu=u;bk=j;}
          }
        }
        if(bu<0){bad=true;break;}
        got[bu]=1;pos[bu]=k;ord[k++]=bu;rc[bu]=bk;
      }
      if(bad){bestpk=9998;break;}
      int pk;long cost=warmEval(pk);
      if(cost<bestcost||(cost==bestcost&&pk<bestpk)){bestcost=cost;bestpk=pk;bo=ord;br=rc;}
      double ts=now(),dur=min(warmsecs/3+.01,max(.02,warmEnd-ts)),T=12;
      for(long it=0;pk>REG;it++){
        if((it&255)==0){double f=(now()-ts)/dur;if(f>=1)break;T=20*pow(.02,f);}
        int u=ord[ri(m)],pu=pos[u];
        if(ri(4)==0){
          int la=1+ri(8),lb=1+ri(12);if(pu+la+lb>m)continue;bool dep=false;
          for(int t=pu+la;t<pu+la+lb&&!dep;t++){Rec&q=R[ord[t]][rc[ord[t]]];int aa=pos[q.a],bb=pos[q.b];dep=(aa>=pu&&aa<pu+la)||(bb>=pu&&bb<pu+la);}
          if(dep)continue;
          auto B=ord.begin()+pu;rotate(B,B+la,B+la+lb);
          int np;long nc=warmEval(np);
          if(nc<=cost||ru()<exp((cost-nc)/T)){cost=nc;pk=np;for(int t=pu;t<pu+la+lb;t++)pos[ord[t]]=t;}
          else rotate(B,B+lb,B+la+lb);
        }else if(ri(3)){
          Rec&r=R[u][rc[u]];int lo=max(pos[r.a],pos[r.b])+1,hi=pu;
          for(int t=pu+1;t<m;t++){Rec&q=R[ord[t]][rc[ord[t]]];if(q.a==u||q.b==u)break;hi=t;}
          if(hi<=lo)continue;int to=ri(4)?lo+ri(hi-lo+1):(ri(2)?lo:hi);if(to==pu)continue;
          if(to<pu)rotate(ord.begin()+to,ord.begin()+pu,ord.begin()+pu+1);else rotate(ord.begin()+pu,ord.begin()+pu+1,ord.begin()+to+1);
          int np;long nc=warmEval(np);
          if(nc<=cost||ru()<exp((cost-nc)/T)){cost=nc;pk=np;for(int t=min(to,pu);t<=max(to,pu);t++)pos[ord[t]]=t;}
          else{if(to<pu)rotate(ord.begin()+to,ord.begin()+to+1,ord.begin()+pu+1);else rotate(ord.begin()+pu,ord.begin()+to,ord.begin()+to+1);}
        }else{
          if(R[u].size()<2)continue;int j=ri(R[u].size()),o=rc[u];if(j==o)continue;Rec&r=R[u][j];
          if(pos[r.a]>=pu||pos[r.b]>=pu)continue;
          rc[u]=j;int np;long nc=warmEval(np);
          if(nc<=cost||ru()<exp((cost-nc)/T)){cost=nc;pk=np;}else rc[u]=o;
        }
        if(cost<bestcost||(cost==bestcost&&pk<bestpk)){bestcost=cost;bestpk=pk;bo=ord;br=rc;}
      }
      if(bestpk<=REG)orderok=true;
    }
    if(bo.empty()){ // safety: deterministic closure order
      vector<char> got(n,0);for(int i=0;i<s0;i++)got[i]=1;
      int k=0;while(k<m){int bu=-1,bk=0;for(int u=s0;u<n;u++)if(!got[u])for(int j=0;j<(int)R[u].size();j++){Rec&r=R[u][j];if(got[r.a]&&got[r.b]){bu=u;bk=j;break;}}if(bu<0)break;got[bu]=1;ord[k++]=bu;rc[bu]=bk;}bo=ord;br=rc;
    }
    ord=bo;rc=br;

    vector<Inst> seq;
    auto makeSingle=[&](){
      seq.clear();
      for(int t=0;t<m;t++){int u=ord[t];Rec r=R[u][rc[u]];seq.push_back({(short)u,r.a,r.b,r.op});}
    };

    // Recompute-aware warm emission. Registers are simulated only to decide eviction; seq records the true instance stream.
    if(getenv("ISASINGLE"))makeSingle();
    else{
      const int INF=1<<28;
      vector<vector<int>> uses(n);
      for(int t=0;t<m;t++){Rec&r=R[ord[t]][rc[ord[t]]];uses[r.a].push_back(t);if(r.b!=r.a)uses[r.b].push_back(t);}
      for(auto&u:uses)u.erase(unique(u.begin(),u.end()),u.end());
      vector<int> up(n,0),pin(n,0),where(n,-1),comp(n,0),instk(n,0);
      vector<int> frR;vector<char> usedR(REG+2,0);
      for(int ii=0;ii<s0;ii++){
        if(!uses[ii].empty()){where[ii]=ii;usedR[ii]=1;comp[ii]=1;}
        else comp[ii]=1;
      }
      for(int ii=REG-1;ii>=0;ii--)if(!usedR[ii])frR.push_back(ii);
      auto nuse=[&](int v)->int{return up[v]<(int)uses[v].size()?uses[v][up[v]]:INF;};
      auto deadNow=[&](int v)->bool{return pin[v]==0&&nuse(v)>=INF;};
      int k=0,badflag=0;const int KMAX=80;
      vector<int> memoE(n*20,-2);
      std::function<int(int,int)> est=[&](int v,int depth)->int{
        if(where[v]>=0)return 0;
        if(v<s0||!comp[v]||instk[v]||depth<0)return INF;
        int key=v*20+depth;if(memoE[key]!=-2)return memoE[key];
        int best=INF;
        for(int jj=0;jj<(int)R[v].size();jj++){
          Rec&r=R[v][jj];if(r.a==v||r.b==v)continue;
          int ca=(where[r.a]>=0)?0:((r.a<s0||!comp[r.a]||instk[r.a]||depth==0)?INF:est(r.a,depth-1));
          int cb=(where[r.b]>=0)?0:((r.b<s0||!comp[r.b]||instk[r.b]||depth==0)?INF:est(r.b,depth-1));
          if(ca>=INF||cb>=INF)continue;
          long c=1L+ca+cb;if(c<best)best=(int)c;
        }
        memoE[key]=best;return best;
      };
      auto memoClear=[&](){fill(memoE.begin(),memoE.end(),-2);};
      auto evict=[&]()->int{
        int bv=-1;long long bk=-(1LL<<50);int bc=INF;memoClear();
        for(int vv=s0;vv<n;vv++){
          if(where[vv]<0||pin[vv]||!comp[vv])continue;
          int nu=nuse(vv),ec=INF;
          for(int jj=0;jj<(int)R[vv].size();jj++){Rec&r=R[vv][jj];if(r.a==vv||r.b==vv)continue;
            int ca=(where[r.a]>=0)?0:est(r.a,8);int cb=(where[r.b]>=0)?0:est(r.b,8);
            if(ca<INF&&cb<INF){long cc=1L+ca+cb;if(cc<ec)ec=(int)cc;}}
          if(ec>=INF)continue;
          long long key=(long long)nu-(long long)ec*10000;
          if(key>bk){bk=key;bv=vv;bc=ec;}
        }
        if(bv<0)return -1;
        int d=where[bv];where[bv]=-1;return d;
      };
      auto release=[&](int v){
        if(where[v]>=0&&pin[v]==0&&deadNow(v)){frR.push_back(where[v]);where[v]=-1;}
      };
      auto pickDst=[&](int a,int b)->int{
        for(int o:{a,b})if(where[o]>=0&&pin[o]==0&&deadNow(o))return where[o];
        if(!frR.empty()){int d=frR.back();frR.pop_back();return d;}
        return evict();
      };
      std::function<bool(int,int)> remat=[&](int v,int depth)->bool{
        if(where[v]>=0)return true;
        if(v<s0||!comp[v]||depth<0||instk[v])return false;
        if(k>=KMAX)return false;
        memoClear();int bj=-1;long be=INF;
        for(int jj=0;jj<(int)R[v].size();jj++){
          Rec&r=R[v][jj];if(r.a==v||r.b==v)continue;
          int ca=(where[r.a]>=0)?0:est(r.a,depth-1);
          int cb=(where[r.b]>=0)?0:est(r.b,depth-1);
          if(ca>=INF||cb>=INF)continue;
          long c=1L+ca+cb;if(c<be){be=c;bj=jj;}
        }
        if(bj<0)return false;
        Rec r=R[v][bj];instk[v]=1;pin[r.a]++;pin[r.b]++;
        bool okk=true;int o1=r.a,o2=r.b;memoClear();
        if(est(r.b,depth-1)>est(r.a,depth-1)){o1=r.b;o2=r.a;}
        for(int o:{o1,o2})if(where[o]<0&&!remat(o,depth-1)){okk=false;break;}
        pin[r.a]--;pin[r.b]--;
        if(!okk){instk[v]=0;return false;}
        int ra=where[r.a],rb=where[r.b],d=pickDst(r.a,r.b);
        if(d<0){instk[v]=0;return false;}
        seq.push_back({(short)v,r.a,r.b,r.op});k++;
        for(int o:{r.a,r.b})if(where[o]==d)where[o]=-1;
        release(r.a);release(r.b);where[v]=d;instk[v]=0;return true;
      };
      memoClear();
      for(int t=0;t<m;t++){
        if(k>KMAX){badflag=2;break;}
        int u=ord[t];Rec r=R[u][rc[u]];
        if(where[u]>=0){
          while(up[r.a]<(int)uses[r.a].size()&&uses[r.a][up[r.a]]<=t)up[r.a]++;
          while(up[r.b]<(int)uses[r.b].size()&&uses[r.b][up[r.b]]<=t)up[r.b]++;
          comp[u]=1;continue;
        }
        pin[r.a]++;pin[r.b]++;
        int o1=r.a,o2=r.b;memoClear();
        if(est(r.b,3)>est(r.a,3)){o1=r.b;o2=r.a;}
        bool okk=true;
        for(int o:{o1,o2})if(where[o]<0&&!remat(o,16)){okk=false;break;}
        if(!okk){badflag=1;break;}
        while(up[r.a]<(int)uses[r.a].size()&&uses[r.a][up[r.a]]<=t)up[r.a]++;
        while(up[r.b]<(int)uses[r.b].size()&&uses[r.b][up[r.b]]<=t)up[r.b]++;
        pin[r.a]--;pin[r.b]--;
        int ra=where[r.a],rb=where[r.b],d=pickDst(r.a,r.b);
        if(d<0){badflag=3;break;}
        seq.push_back({(short)u,r.a,r.b,r.op});
        for(int o:{r.a,r.b})if(where[o]==d)where[o]=-1;
        release(r.a);release(r.b);where[u]=d;comp[u]=1;
        if(deadNow(u)){frR.push_back(d);where[u]=-1;}
      }
      vector<int> cnt(n,0);for(auto&x:seq)cnt[x.v]++;
      bool complete=!badflag;
      for(int u=s0;u<n;u++)if(cnt[u]==0)complete=false;
      if(!complete)makeSingle();
    }

    // ---------- exact backward value-liveness evaluator, with cache ----------
    vector<LiveSet> before(MAXL+1);
    vector<short> dem(MAXL,0),bcount(MAXL+1,0);
    vector<int> prefA(MAXL+1,0),prefS(MAXL+1,0);
    u64 compMask[WORDS]={0};
    for(int u=s0;u<n;u++)compMask[u>>6]|=1ULL<<(u&63);
    auto badCount=[&](const LiveSet&s)->int{
      int r=0;for(int i=0;i<WORDS;i++)r+=__builtin_popcountll(s.w[i]&compMask[i]);return r;
    };
    auto backstep=[&](const Inst&x,LiveSet&s,int&cnt,int&d){
      bool dies=(!ltest(s,x.a))||(!ltest(s,x.b));
      cnt-=ltest(s,x.v)?1:0;lkill(s,x.v);
      cnt+=ltest(s,x.a)?0:1;lgen(s,x.a);
      cnt+=ltest(s,x.b)?0:1;lgen(s,x.b);
      d=cnt+1-(dies?1:0);
    };
    auto exces=[&](int d)->int{return d>REG?d-REG:0;};
    auto softc=[&](int d)->int{int z=d-(REG-2);return z>0?z:0;}; // near-wall pressure gradient
    int curArea=0,curSat=0,curBad=0;
    auto fullEval=[&](){
      int len=(int)seq.size();LiveSet s;lzero(s);before[len]=s;bcount[len]=0;
      curArea=curSat=0;int cnt=0;
      for(int i=len-1;i>=0;i--){
        int d;backstep(seq[i],s,cnt,d);
        before[i]=s;bcount[i]=(short)cnt;dem[i]=(short)d;
        curArea+=exces(d);curSat+=softc(d);
      }
      prefA[0]=prefS[0]=0;
      for(int i=0;i<len;i++){prefA[i+1]=prefA[i]+exces(dem[i]);prefS[i+1]=prefS[i]+softc(dem[i]);}
      curBad=badCount(s);
    };
    fullEval();
    if(getenv("ISADBG")){
      FILE*df=fopen("seqdump.txt","w");
      if(df){fprintf(df,"%d %d %d %d\n",(int)seq.size(),curArea,curBad,bestpk);for(int z=0;z<(int)seq.size();z++)fprintf(df,"%d %d %d %d %c\n",z,seq[z].v,seq[z].a,seq[z].b,seq[z].op);fclose(df);}
    }
    int initLen=(int)seq.size(),initArea=curArea,initBad=curBad;
    vector<int> cntVal(n,0);for(auto&x:seq)cntVal[x.v]++;

    double lam0=0.45,lam1=4.95;
    if(getenv("ISAL0"))lam0=atof(getenv("ISAL0"));
    if(getenv("ISAL1"))lam1=atof(getenv("ISAL1"));
    double lambda=lam0,badpen=100.0,softw=0.01,dupw=0.0,dupw0=0.0,dupw1=0.0;
    if(getenv("ISASW"))softw=atof(getenv("ISASW"));
    if(getenv("ISADW"))dupw1=atof(getenv("ISADW"));
    if(getenv("ISADW0"))dupw0=atof(getenv("ISADW0"));
    dupw=dupw0;
    int dupcap=999;if(getenv("ISACAP"))dupcap=atoi(getenv("ISACAP"));
    auto scoreOf=[&](int len,int ar,int st,int bd)->double{
      int ex=len-m;if(ex<0)ex=0;
      return len+dupw*ex+lambda*ar+softw*st+badpen*bd;
    };
    double curScore=scoreOf((int)seq.size(),curArea,curSat,curBad);
    vector<Inst> bestseq;
    int bestlen=1<<30,bestArea=1<<30;
    auto trackBest=[&](){
      if(curBad==0&&curArea==0&&(int)seq.size()<bestlen){bestlen=(int)seq.size();bestseq=seq;bestArea=curArea;}
    };
    trackBest();

    // Greedy exact duplicate cleanup: remat-emission often leaves copies that are dead or unnecessary
    // once true backward lifetimes are used. This is cheap because duplicates are few.
    auto evalOnly=[&](const vector<Inst>&q,int&A,int&S,int&B){
      LiveSet s;lzero(s);int cnt=0;A=S=0;
      for(int i=(int)q.size()-1;i>=0;i--){
        int d;backstep(q[i],s,cnt,d);
        A+=exces(d);S+=softc(d);
      }
      B=badCount(s);
    };
    // Exact instance-death evaluator. Reverse value liveness is exact for occupancy, but its
    // in-place correction is conservative around duplicate definitions; this version binds uses forward.
    auto evalExact=[&](const vector<Inst>&q,int&A,int&S,int&B){
      int ql=(int)q.size();
      vector<int> end(ql),ba(ql,-1),bb(ql,-1);
      unordered_map<int,int> lsi;
      for(int i=0;i<ql;i++){
        end[i]=i;
        auto ia=lsi.find(q[i].a);if(ia!=lsi.end()){ba[i]=ia->second;end[ia->second]=i;}
        auto ib=lsi.find(q[i].b);if(ib!=lsi.end()){bb[i]=ib->second;end[ib->second]=i;}
        lsi[q[i].v]=i;
      }
      vector<int> sl(ns,-2);
      for(int i=0;i<ql;i++){if(q[i].a<ns)sl[q[i].a]=i;if(q[i].b<ns)sl[q[i].b]=i;}
      LiveSet s;lzero(s);int cnt=0;A=S=0;
      for(int i=ql-1;i>=0;i--){
        bool dies=false;
        if(ba[i]>=0&&end[ba[i]]==i)dies=true;
        if(bb[i]>=0&&end[bb[i]]==i)dies=true;
        if(q[i].a<ns&&sl[q[i].a]==i)dies=true;
        if(q[i].b<ns&&sl[q[i].b]==i)dies=true;
        cnt-=ltest(s,q[i].v)?1:0;lkill(s,q[i].v);
        cnt+=ltest(s,q[i].a)?0:1;lgen(s,q[i].a);
        cnt+=ltest(s,q[i].b)?0:1;lgen(s,q[i].b);
        int d=cnt+1-(dies?1:0);
        A+=exces(d);S+=softc(d);
      }
      B=badCount(s);
    };
    for(int pass=0;pass<80;pass++){
      int bi=-1,bA=0,bS=0,bB=0;double bs=curScore;
      for(int i=0;i<(int)seq.size();i++){
        int x=seq[i].v;if(cntVal[x]<2)continue;
        vector<Inst> q=seq;q.erase(q.begin()+i);
        int aa,ss,bb;evalOnly(q,aa,ss,bb);
        double sc=scoreOf((int)q.size(),aa,ss,bb);
        if(sc<bs-1e-9){bs=sc;bi=i;bA=aa;bS=ss;bB=bb;}
      }
      if(bi<0)break;
      cntVal[seq[bi].v]--;seq.erase(seq.begin()+bi);
      fullEval();curScore=scoreOf((int)seq.size(),curArea,curSat,curBad);trackBest();
    }

    // Incremental trial after the sequence has been physically mutated. Cache still describes the old sequence.
    long long recomputed=0,trials=0;
    auto trialEval=[&](int p,int q0,int q1,int&na,int&ns,int&nb,int&fc){
      trials++;
      int dA=-(prefA[q0]-prefA[p]);
      int dS=-(prefS[q0]-prefS[p]);
      LiveSet s=before[q0];int cnt=bcount[q0];
      for(int i=q1-1;i>=p;i--){
        int d;backstep(seq[i],s,cnt,d);recomputed++;
        dA+=exces(d);dS+=softc(d);
      }
      int i=p;
      while(true){
        if(leq(s,before[i])){nb=curBad;fc=i;break;} // converged prefix has the incumbent's validity state
        if(i==0){nb=badCount(s);fc=0;break;}
        --i;
        int d;backstep(seq[i],s,cnt,d);recomputed++;
        dA+=exces(d)-exces(dem[i]);
        dS+=softc(d)-softc(dem[i]);
      }
      na=curArea+dA;ns=curSat+dS;
    };

    double tend=t0+secs,saStart=now(),saDur=max(0.01,tend-saStart);
    long iters=0,accepts=0,cachebad=0;
    double frac=0,T=5.0;
    auto judge=[&](int p,int q0,int q1)->bool{
      int na,nsat,nb,fc;trialEval(p,q0,q1,na,nsat,nb,fc);
      double nc=scoreOf((int)seq.size(),na,nsat,nb);
      if(nb==0&&(int)seq.size()<bestlen){
        if(na==0){bestlen=(int)seq.size();bestseq=seq;bestArea=0;} // keep even rejected feasible improvements
        else if(na<=4){
          int ea,es,eb;evalExact(seq,ea,es,eb);
          if(ea==0&&eb==0){bestlen=(int)seq.size();bestseq=seq;bestArea=0;}
        }
      }
      bool acc=nc<=curScore||ru()<exp((curScore-nc)/T);
      if(acc){
        accepts++;
        int newlen=(int)seq.size(),shift=q1-q0,oldlen=newlen-shift;
        if(shift){
          int nbnd=oldlen-q0+1;
          memmove(&before[q1],&before[q0],sizeof(LiveSet)*nbnd);
          memmove(&bcount[q1],&bcount[q0],sizeof(short)*nbnd);
          int ninst=oldlen-q0;
          if(ninst>0)memmove(&dem[q1],&dem[q0],sizeof(short)*ninst);
        }
        LiveSet s=before[q1];int cnt=bcount[q1];
        for(int i=q1-1;i>=fc;i--){
          int d;backstep(seq[i],s,cnt,d);
          before[i]=s;bcount[i]=(short)cnt;dem[i]=(short)d;
        }
        prefA[0]=prefS[0]=0;
        for(int i=0;i<newlen;i++){prefA[i+1]=prefA[i]+exces(dem[i]);prefS[i+1]=prefS[i]+softc(dem[i]);}
        curArea=na;curSat=nsat;curBad=nb;curScore=nc;
        if((accepts&1023)==0){
          int aa,ss,bb;evalOnly(seq,aa,ss,bb);
          if(aa!=curArea||ss!=curSat||bb!=curBad)cachebad++;
        }
        trackBest();
      }
      return acc;
    };
    auto randomInstanceOf=[&](int x)->int{
      int found=-1,cnt=0;
      for(int i=0;i<(int)seq.size();i++)if(seq[i].v==x){cnt++;if(ri(cnt)==0)found=i;}
      return found;
    };
    auto chooseRecipeNear=[&](int x,int posn)->Rec{
      static int ld[MAXV];
      for(int i=0;i<n;i++)ld[i]=-1000000;
      for(int i=0;i<s0;i++)ld[i]=0;
      for(int i=0;i<posn;i++)ld[seq[i].v]=i;
      int best=0;long long bs=(1LL<<60);
      int any=0;
      for(int j=0;j<(int)R[x].size();j++){
        Rec&r=R[x][j];
        if(ld[r.a]<0||ld[r.b]<0)continue;
        long sc=(long)(posn-ld[r.a])+(long)(posn-ld[r.b])+ri(3);
        if(sc<bs){bs=sc;best=j;any=1;}
      }
      return R[x][any?best:0];
    };
    auto chooseRecipeLive=[&](int x,int posn)->Rec{
      static int ld[MAXV];
      for(int i=0;i<n;i++)ld[i]=-1000000;
      for(int i=0;i<s0;i++)ld[i]=0;
      for(int i=0;i<posn;i++)ld[seq[i].v]=i;
      int best=0;long long bs=-(1LL<<60);
      for(int j=0;j<(int)R[x].size();j++){
        Rec&r=R[x][j];
        long long sc=(ltest(before[posn],r.a)?1000000:0)+(ltest(before[posn],r.b)?1000000:0)
          -(posn-ld[r.a])-(posn-ld[r.b])-ri(50);
        if(sc>bs){bs=sc;best=j;}
      }
      return R[x][best];
    };
    auto legalWindow=[&](int i,int&lo,int&hi)->bool{
      int len=(int)seq.size(),x=seq[i].v,dep=-1;
      for(int o:{(int)seq[i].a,(int)seq[i].b})if(o>=s0){
        int lp=-1;
        for(int q=i-1;q>=0;q--)if(seq[q].v==o){lp=q;break;}
        if(lp<0)return false;
        if(lp>dep)dep=lp;
      }
      lo=dep+1;
      int fu=-1;
      for(int q=i+1;q<len;q++){
        if(seq[q].v==x)break;
        if(seq[q].a==x||seq[q].b==x){fu=q;break;}
      }
      hi=(fu>=0?fu-1:len-1);
      return hi>=lo;
    };

    while(true){
      if((iters&1023)==0){
        double nw=now();if(nw>=tend)break;
        frac=(nw-saStart)/saDur;T=5.0*pow(0.0008,frac);dupw=dupw0+(dupw1-dupw0)*frac;
        lambda=lam0+(lam1-lam0)*frac;
        curScore=scoreOf((int)seq.size(),curArea,curSat,curBad); // weights drift with frac; keep incumbent score comparable
      }
      iters++;
      int len=(int)seq.size();if(len<2)break;
      bool pressure=curArea>0;
      int mv=ri(100);
      bool done=false;

      // Targeted remat/sink around overflow slots while pressure exists.
      if(pressure&&mv<32){
        int t=-1;
        for(int z=0;z<24;z++){int q=ri(len);if(dem[q]>REG){t=q;break;}}
        if(t<0){for(int q=0;q<len;q++)if(dem[q]>REG){t=q;break;}}
        if(t>=0){
          static int ldv[MAXV],nuv[MAXV];
          for(int z=0;z<n;z++){ldv[z]=-1000000;nuv[z]=-1;}
          for(int z=0;z<s0;z++)ldv[z]=0;
          for(int z=0;z<t;z++)ldv[seq[z].v]=z;
          for(int z=t+1;z<len;z++){
            if(nuv[seq[z].a]<0)nuv[seq[z].a]=z;
            if(nuv[seq[z].b]<0)nuv[seq[z].b]=z;
          }
          int x=-1;long long bx=-(1LL<<60);
          for(int v2=s0;v2<n;v2++)if(ltest(before[t],v2)&&nuv[v2]>t){
            long long sc=(long long)(t-ldv[v2])+(nuv[v2]-t)+ri(12);
            if(sc>bx){bx=sc;x=v2;}
          }
          if(x>=0){
            int j=-1;for(int q=t-1;q>=0;q--)if(seq[q].v==x){j=q;break;}
            if(j>=0){
              int fu=-1;
              for(int q=j+1;q<len;q++){if(seq[q].v==x)break;if(seq[q].a==x||seq[q].b==x){fu=q;break;}}
              if(fu>t&&(mv%3==0)){
                int lo=j+1,hi=fu-1;
                if(hi>=lo){
                  int f=(ri(100)<70)?hi:(lo+ri(hi-lo+1));if(f==j)continue;
                  Inst tmp=seq[j];seq.erase(seq.begin()+j);seq.insert(seq.begin()+f,tmp);
                  int p=min(j,f),q0=max(j,f)+1;
                  if(judge(p,q0,q0))done=true;
                  else{seq.erase(seq.begin()+f);seq.insert(seq.begin()+j,tmp);}
                }
              }else{
                int u=-1;
                for(int q=t+1;q<len;q++){if(seq[q].v==x)break;if(seq[q].a==x||seq[q].b==x){u=q;break;}}
                if(u>=0&&(mv%3==1)){
                  int ulo=0,uhi=len-1;
                  if(legalWindow(u,ulo,uhi)){
                    int hi2=min(u-1,min(uhi,t-1));
                    if(hi2>=ulo){
                      int f=(ri(100)<70)?hi2:(ulo+ri(hi2-ulo+1));
                      if(f!=u){
                        Inst tmp=seq[u];seq.erase(seq.begin()+u);seq.insert(seq.begin()+f,tmp);
                        int p=min(u,f),q0=max(u,f)+1;
                        if(judge(p,q0,q0))done=true;
                        else{seq.erase(seq.begin()+f);seq.insert(seq.begin()+u,tmp);}
                      }
                    }
                  }
                }
                bool tryrc=(mv%3==2&&ri(2)==0);
                if(!done&&tryrc&&(int)R[x].size()>1){
                  static int ld2[MAXV];
                  for(int z=0;z<n;z++)ld2[z]=-1;
                  for(int z=0;z<s0;z++)ld2[z]=0;
                  for(int z=0;z<j;z++)ld2[seq[z].v]=z;
                  int pick=-1;long long rs=-(1LL<<60);
                  for(int jj=0;jj<(int)R[x].size();jj++){
                    Rec&r=R[x][jj];
                    if(ld2[r.a]<0||ld2[r.b]<0)continue;
                    long long sc=(ltest(before[j],r.a)?1000000:0)+(ltest(before[j],r.b)?1000000:0)
                      -(j-ld2[r.a])-(j-ld2[r.b])-ri(50);
                    if(sc>rs){rs=sc;pick=jj;}
                  }
                  if(pick>=0){
                    Inst old=seq[j];Rec r=R[x][pick];
                    if(r.a!=old.a||r.b!=old.b||r.op!=old.op){
                      seq[j].a=r.a;seq[j].b=r.b;seq[j].op=r.op;
                      if(judge(j,j+1,j+1))done=true;
                      else seq[j]=old;
                    }
                  }
                }
                if(!done&&!tryrc&&u>=0&&len<MAXL-2&&len<m+dupcap){
                  Rec r=chooseRecipeLive(x,u);
                  Inst nw{(short)x,r.a,r.b,r.op};
                  seq.insert(seq.begin()+u,nw);cntVal[x]++;
                  if(judge(u,u,u+1))done=true;
                  else{seq.erase(seq.begin()+u);cntVal[x]--;}
                }
              }
            }
          }
        }
        if(done)continue;
        if(mv<20)continue;
      }

      if(mv<(pressure?55:28)){ // reposition: usually one instruction, sometimes a valid adjacent-block swap
        if(ri(4)==0){
          int la=1+ri(5),lb=1+ri(8),a=ri(len);
          if(a+la+lb>len)continue;
          bool dep=false;
          for(int t=a+la;t<a+la+lb&&!dep;t++){
            for(int z=a;z<a+la;z++)if(seq[t].a==seq[z].v||seq[t].b==seq[z].v){dep=true;break;}
          }
          if(dep)continue;
          rotate(seq.begin()+a,seq.begin()+a+la,seq.begin()+a+la+lb);
          if(!judge(a,a+la+lb,a+la+lb))rotate(seq.begin()+a,seq.begin()+a+lb,seq.begin()+a+la+lb);
        }else{
          int i=ri(len),lo=0,hi=len-1;
          if(!legalWindow(i,lo,hi)||hi<=lo)continue;
          int f=(ri(3)==0)?(ri(2)?lo:hi):(lo+ri(hi-lo+1));if(f==i)continue;
          Inst tmp=seq[i];seq.erase(seq.begin()+i);seq.insert(seq.begin()+f,tmp);
          int p=min(i,f),q0=max(i,f)+1;
          if(!judge(p,q0,q0)){seq.erase(seq.begin()+f);seq.insert(seq.begin()+i,tmp);}
        }
      }else if(mv<(pressure?67:72)){ // merge duplicate instance, chosen directly from duplicated values
        int x=-1,dc=0;
        for(int v2=s0;v2<n;v2++)if(cntVal[v2]>1){dc++;if(ri(dc)==0)x=v2;}
        if(x<0)continue;
        int i=-1,oc=0;
        for(int q=0;q<len;q++)if(seq[q].v==x){oc++;if(ri(oc)==0)i=q;}
        if(i<0)continue;
        bool first=true;for(int q=0;q<i;q++)if(seq[q].v==x){first=false;break;}
        if(first){ // deleting the first instance is invalid if anything uses it before the next copy
          bool badfirst=false;
          for(int q=i+1;q<len;q++){if(seq[q].v==x)break;if(seq[q].a==x||seq[q].b==x){badfirst=true;break;}}
          if(badfirst)continue;
        }
        Inst tmp=seq[i];seq.erase(seq.begin()+i);cntVal[x]--;
        if(!judge(i,i+1,i)){seq.insert(seq.begin()+i,tmp);cntVal[x]++;}
      }else if(mv<(pressure?71:82)){ // insert duplicate
        if(len>=MAXL-2||len>=m+dupcap)continue;
        int x=s0+ri(m);if(R[x].empty())continue;
        int posn=ri(len+1);
        Rec r=pressure?chooseRecipeLive(x,posn):R[x][ri((int)R[x].size())];
        seq.insert(seq.begin()+posn,{(short)x,r.a,r.b,r.op});cntVal[x]++;
        if(!judge(posn,posn,posn+1)){seq.erase(seq.begin()+posn);cntVal[x]--;}
      }else{ // recipe change, restricted to operands already defined before the instance
        int i=ri(len),x=seq[i].v;
        if((int)R[x].size()<2)continue;
        static int ld[MAXV];
        for(int q=0;q<n;q++)ld[q]=-1;
        for(int q=0;q<s0;q++)ld[q]=0;
        for(int q=0;q<i;q++)ld[seq[q].v]=q;
        int pick=-1;long long brsc=-(1LL<<60);
        for(int j=0;j<(int)R[x].size();j++){
          Rec&r=R[x][j];
          if(ld[r.a]>=0&&ld[r.b]>=0){
            long long sc=(ltest(before[i],r.a)?1000000:0)+(ltest(before[i],r.b)?1000000:0)
              -(i-ld[r.a])-(i-ld[r.b])-ri(50);
            if(sc>brsc){brsc=sc;pick=j;}
          }
        }
        if(pick<0)continue;
        Inst old=seq[i];Rec r=R[x][pick];
        if(r.a==old.a&&r.b==old.b&&r.op==old.op)continue;
        seq[i].a=r.a;seq[i].b=r.b;seq[i].op=r.op;
        if(!judge(i,i+1,i+1))seq[i]=old;
      }
    }

    fprintf(stderr,"iters=%ld acc=%ld bestlen=%d area=%d warmpk=%d initL=%d initA=%d initB=%d rec/trial=%.1f cb=%ld\n",iters,accepts,bestlen,bestArea,bestpk,initLen,initArea,initBad,trials?(double)recomputed/trials:0.0,cachebad);
    if(bestlen>(1<<29)){
      printf("F %s %d %d %.2f\n",id.c_str(),m,bestpk,now()-t0);fflush(stdout);continue;
    }

    // Final exact cleanup: drop instructions whose values neither are targets nor feed a kept
    // later instruction, then remove copies proved redundant by the exact evaluator.
    {
      bool outer=true;
      while(outer){
        outer=false;
        vector<char> need(n,0),keep(bestseq.size(),0);
        for(int i=(int)bestseq.size()-1;i>=0;i--){
          int v=bestseq[i].v;
          keep[i]=isTarget[v]||need[v];
          if(keep[i]){need[bestseq[i].a]=1;need[bestseq[i].b]=1;}
        }
        vector<Inst> q;
        for(int i=0;i<(int)bestseq.size();i++)if(keep[i])q.push_back(bestseq[i]);
        if(q.size()<bestseq.size()){bestseq=q;outer=true;}
        vector<int> cc(n,0);for(auto&x:bestseq)cc[x.v]++;
        for(int i=0;i<(int)bestseq.size();i++)if(cc[bestseq[i].v]>1){
          q=bestseq;q.erase(q.begin()+i);
          int aa,ss,bb;evalExact(q,aa,ss,bb);
          if(aa==0&&bb==0){bestseq=q;outer=true;break;}
        }
      }
      bestlen=(int)bestseq.size();
    }
    fprintf(stderr,"finallen=%d\n",bestlen);
    if(getenv("ISADBG")){
      FILE*df=fopen("bestdump.txt","w");
      if(df){for(int z=0;z<(int)bestseq.size();z++)fprintf(df,"%d %d %d %d %c\n",z,bestseq[z].v,bestseq[z].a,bestseq[z].b,bestseq[z].op);fclose(df);}
    }

    // ---------- emission: instance sequence -> register program ----------
    int BL=(int)bestseq.size();
    vector<int> end(BL),binda(BL),bindb(BL);
    unordered_map<int,int> lasti;
    for(int i=0;i<BL;i++){
      end[i]=i;binda[i]=bindb[i]=-1;
      auto ia=lasti.find(bestseq[i].a);
      if(ia!=lasti.end()){binda[i]=ia->second;end[ia->second]=i;}
      auto ib=lasti.find(bestseq[i].b);
      if(ib!=lasti.end()){bindb[i]=ib->second;end[ib->second]=i;}
      lasti[bestseq[i].v]=i;
    }
    vector<int> where(n,-1),free2;
    for(int i=REG-1;i>=ns;i--)free2.push_back(i);
    for(int i=0;i<ns;i++)where[i]=i;
    vector<int> slast(ns,-2);
    for(int t=0;t<BL;t++){
      if(bestseq[t].a<ns)slast[bestseq[t].a]=t;
      if(bestseq[t].b<ns)slast[bestseq[t].b]=t;
    }
    for(int si=0;si<ns;si++)if(slast[si]==-2){free2.push_back(where[si]);where[si]=-1;}
    vector<int> ireg(BL,-1);
    vector<vector<int>> deadat(BL+1);
    for(int j=0;j<BL;j++)deadat[end[j]].push_back(j);
    string out;char tmp[64];bool bademit=false;
    for(int t=0;t<BL;t++){
      int aa=bestseq[t].a,bb=bestseq[t].b;
      int ra=where[aa],rb=where[bb];
      if(ra<0||rb<0){fprintf(stderr,"emit t=%d opdmiss a=%d b=%d wa=%d wb=%d\n",t,aa,bb,ra,rb);bademit=true;break;}
      int d=-1;
      if(binda[t]>=0&&end[binda[t]]==t)d=ireg[binda[t]];
      else if(bindb[t]>=0&&end[bindb[t]]==t)d=ireg[bindb[t]];
      else if(aa<ns&&slast[aa]==t)d=where[aa];
      else if(bb<ns&&slast[bb]==t)d=where[bb];
      else{
        if(free2.empty()){fprintf(stderr,"emit t=%d FREEEMPTY\n",t);bademit=true;break;}
        d=free2.back();free2.pop_back();
      }
      snprintf(tmp,sizeof(tmp)," %c %d %d %d",bestseq[t].op,ra,rb,d);out+=tmp;
      where[bestseq[t].v]=d;ireg[t]=d;
      for(int j:deadat[t]){
        int rj=ireg[j];
        if(rj<0)continue;
        if(rj==d&&j!=t){ireg[j]=-2;continue;} // overwritten dying operand; new value still occupies the register
        free2.push_back(rj);ireg[j]=-2;
      }
      for(int si=0;si<ns;si++)if(slast[si]==t&&where[si]>=0&&where[si]!=d){
        free2.push_back(where[si]);where[si]=-1;
      }
      if(aa<ns&&slast[aa]==t&&where[aa]==d)where[aa]=-1;
      if(bb<ns&&slast[bb]==t&&where[bb]==d)where[bb]=-1;
    }
    if(bademit){
      printf("F %s %d %d %.2f emit\n",id.c_str(),m,bestpk,now()-t0);fflush(stdout);continue;
    }
    printf("P %s %d %d %.2f |%s\n",id.c_str(),m,REG,now()-t0,out.c_str());
    fflush(stdout);
  }
  return 0;
}
