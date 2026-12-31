// Fit a value set into 48 registers: anneal the evaluation order and the recipe of every value.
// argv: secs_per_set seed [registers]; stdin lines: id limit ns starts.. nt targets.. nv vals..
// output: "P id n peak secs | op a b d ..." when it fits, else "F id n bestpeak secs"
#include <algorithm>
#include <cmath>
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <ctime>
#include <iostream>
#include <sstream>
#include <string>
#include <unordered_map>
#include <vector>
#include <functional>
using namespace std;typedef unsigned long long u64;typedef unsigned __int128 u128;
static u64 X;static inline u64 rn(){X^=X<<13;X^=X>>7;X^=X<<17;return X*0x2545F4914F6CDD1DULL;}
static inline int ri(int n){return (int)(((u128)rn()*(unsigned)n)>>64);}static inline double ru(){return (rn()>>11)*0x1p-53;}
static double now(){return (double)clock()/CLOCKS_PER_SEC;}
struct Rec{char op;short a,b;};
int main(int c,char**v){double secs=atof(v[1]);X=atoll(v[2])*0x9E3779B97F4A7C15ULL|1;int REG=c>3?atoi(v[3]):48;string line;
 while(getline(cin,line)){istringstream in(line);string id;u64 L;int ns,nt,nv;if(!(in>>id>>L>>ns))continue;vector<u64> val;vector<u64> S(ns);for(auto&x:S)in>>x;in>>nt;vector<u64> G(nt);for(auto&x:G)in>>x;in>>nv;vector<u64> V(nv);for(auto&x:V)in>>x;int nk=0;if(!(in>>nk))nk=0; // the first nk values are listed in a known good order
  unordered_map<u64,int> ix;vector<int> reg0;for(int i=0;i<ns;i++)if(!ix.count(S[i])){ix[S[i]]=val.size();val.push_back(S[i]);reg0.push_back(i);}int s0=val.size();
  for(u64 x:V)if(!ix.count(x)){ix[x]=val.size();val.push_back(x);}int n=val.size(),m=n-s0;
  vector<vector<Rec>> R(n);auto put=[&](u64 z,char op,int a,int b){auto it=ix.find(z);if(it!=ix.end()&&it->second>=s0&&it->second!=a&&it->second!=b)R[it->second].push_back({op,(short)a,(short)b});};
  for(int i=0;i<n;i++)for(int j=i;j<n;j++){u64 a=val[i],b=val[j];if(a+b<=L)put(a+b,'+',i,j);if((u128)a*b<=L)put(a*b,'*',i,j);int p=i,q=j;if(a<b)swap(a,b),swap(p,q);if(a>b)put(a-b,'-',p,q);if(a%b==0)put(a/b,'/',p,q);}
  double t0=now();int bestpk=9999;bool ok=false;vector<int> ord(m),pos(n),rc(n),last(n),D(m+1);vector<int> bo,br;
  auto eval=[&](int&pk){ // demand at step t: values alive after it, plus its own result
    for(int i=0;i<n;i++)last[i]=-1;for(int t=0;t<m;t++){Rec&r=R[ord[t]][rc[ord[t]]];last[r.a]=t;last[r.b]=t;}
    static int df[4096];memset(df,0,sizeof(int)*(m+2));for(int i=0;i<s0;i++)if(last[i]>=0){df[0]++;df[last[i]]--;}
    for(int t=0;t<m;t++){int u=ord[t];df[t]++;df[max(last[u],t+1)]--;}
    long cost=0;int cur=0;pk=0;for(int t=0;t<m;t++){cur+=df[t];if(cur>pk)pk=cur;int o=cur-(REG-2);if(o>0)cost+=o*o;}return cost;};
  for(int rs=0;!ok&&(rs==0||now()-t0<secs);rs++){
    // start: depth-first flavoured closure, newest operands preferred
    vector<char> got(n,0);for(int i=0;i<s0;i++){got[i]=1;pos[i]=-1;}int k=0;bool bad=false;vector<double> pr(n);for(auto&x:pr)x=ru();bool hint=nk>0&&rs%3!=2;vector<double> hv(n,1e9);
    if(hint){double z=rs?ru()*6:0;for(int i=0;i<nk;i++)hv[ix[V[i]]]=i+z*ru();for(int g=0;g<6;g++)for(int u=s0;u<n;u++)if(hv[u]<1e9)for(Rec&r:R[u])for(int o:{(int)r.a,(int)r.b})if(o>=s0&&ix[val[o]]==o&&hv[o]>=1e8){double h=hv[u]-.5;if(hv[o]==1e9||-h<hv[o]-1e8)hv[o]=1e8-h;}
      for(auto&x:hv)if(x>=1e8-1e6&&x<1e9)x=1e8-x;}
    while(k<m){int bu=-1,bk=0;double bs=-1e9;for(int u=s0;u<n;u++)if(!got[u])for(int j=0;j<(int)R[u].size();j++){Rec&r=R[u][j];if(got[r.a]&&got[r.b]){double q=min(pos[r.a],pos[r.b])+0.5*max(pos[r.a],pos[r.b]),sc=hint?-hv[u]*1e4+q:q+8*pr[u];if(sc>bs){bs=sc;bu=u;bk=j;}}}
      if(bu<0){bad=true;break;}got[bu]=1;pos[bu]=k;ord[k++]=bu;rc[bu]=bk;}
    if(bad){bestpk=9998;break;}
    int pk;long cost=eval(pk);if(pk<bestpk){bestpk=pk;bo=ord;br=rc;}double ts=now(),dur=min(secs/3+.01,max(.02,t0+secs-ts)),T=12;vector<vector<int>> cons;
    for(long it=0;pk>REG;it++){if((it&255)==0){double f=(now()-ts)/dur;if(f>=1)break;T=(hint?6:20)*pow(hint?.06:.02,f);}
      int u=ord[ri(m)],pu=pos[u];
      if(ri(4)==0){ // swap two neighbouring blocks that do not depend on each other
        int la=1+ri(8),lb=1+ri(12);if(pu+la+lb>m)continue;bool dep=false;for(int t=pu+la;t<pu+la+lb&&!dep;t++){Rec&q=R[ord[t]][rc[ord[t]]];int a=pos[q.a],b=pos[q.b];dep=(a>=pu&&a<pu+la)||(b>=pu&&b<pu+la);}if(dep)continue;
        auto B=ord.begin()+pu;rotate(B,B+la,B+la+lb);int np;long nc=eval(np);if(nc<=cost||ru()<exp((cost-nc)/T)){cost=nc;pk=np;for(int t=pu;t<pu+la+lb;t++)pos[ord[t]]=t;}else rotate(B,B+lb,B+la+lb);
      }else if(ri(3)){ // move u inside its window
        Rec&r=R[u][rc[u]];int lo=max(pos[r.a],pos[r.b])+1,hi=pu;for(int t=pu+1;t<m;t++){Rec&q=R[ord[t]][rc[ord[t]]];if(q.a==u||q.b==u)break;hi=t;}
        if(hi<=lo)continue;int to=ri(4)?lo+ri(hi-lo+1):(ri(2)?lo:hi);if(to==pu)continue;
        if(to<pu)rotate(ord.begin()+to,ord.begin()+pu,ord.begin()+pu+1);else rotate(ord.begin()+pu,ord.begin()+pu+1,ord.begin()+to+1);
        int np;long nc=eval(np);if(nc<=cost||ru()<exp((cost-nc)/T)){cost=nc;pk=np;for(int t=min(to,pu);t<=max(to,pu);t++)pos[ord[t]]=t;}
        else{if(to<pu)rotate(ord.begin()+to,ord.begin()+to+1,ord.begin()+pu+1);else rotate(ord.begin()+pu,ord.begin()+to,ord.begin()+to+1);}
      }else{ // other recipe for u
        if(R[u].size()<2)continue;int j=ri(R[u].size()),o=rc[u];if(j==o)continue;Rec&r=R[u][j];if(pos[r.a]>=pu||pos[r.b]>=pu)continue;
        rc[u]=j;int np;long nc=eval(np);if(nc<=cost||ru()<exp((cost-nc)/T)){cost=nc;pk=np;}else rc[u]=o;}
      if(pk<bestpk){bestpk=pk;bo=ord;br=rc;}}
    if(bestpk<=REG)ok=true;}
  if(ok){  ord=bo;rc=br;int pk;eval(pk);vector<int> reg(n,-1),fr;vector<char> used(REG,0);for(int i=0;i<s0;i++)if(last[i]>=0){reg[i]=reg0[i];used[reg0[i]]=1;}for(int i=REG-1;i>=0;i--)if(!used[i])fr.push_back(i);
  printf("P %s %d %d %.2f |",id.c_str(),m,pk,now()-t0);
  for(int t=0;t<m;t++){int u=ord[t];Rec r=R[u][rc[u]];int ra=reg[r.a],rb=reg[r.b];if(last[r.a]==t)fr.push_back(ra);if(r.b!=r.a&&last[r.b]==t)fr.push_back(rb);if(fr.empty()){printf(" BAD");break;}int d=fr.back();fr.pop_back();reg[u]=d;if(last[u]<=t)fr.push_back(d);printf(" %c %d %d %d",r.op,ra,rb,d);}
  printf("\n");fflush(stdout);continue;}
  // ==== OPUS-SPEC remat simulator v2 (faithful implementation) ====
  ord=bo;rc=br;
  {
  const int INF=1<<28;
  // static uses: value -> sorted steps where it is an operand
  vector<vector<int>> uses(n);
  for(int t=0;t<m;t++){Rec&r=R[ord[t]][rc[ord[t]]];uses[r.a].push_back(t);if(r.b!=r.a)uses[r.b].push_back(t);}
  for(auto&u:uses){u.erase(unique(u.begin(),u.end()),u.end());}
  vector<int> up(n,0),pin(n,0),where(n,-1),comp(n,0),instk(n,0);
  vector<int> frR;vector<char> usedR(REG+2,0);
  for(int ii=0;ii<s0;ii++){where[ii]=reg0[ii];usedR[reg0[ii]]=1;comp[ii]=1;}
  for(int ii=REG-1;ii>=0;ii--)if(!usedR[ii])frR.push_back(ii);
  auto nuse=[&](int v)->int{return up[v]<(int)uses[v].size()?uses[v][up[v]]:INF;};
  auto deadNow=[&](int v)->bool{return v>=s0&&pin[v]==0&&nuse(v)>=INF;};
  string out="";char tmp[64];
  int k=0,badflag=0;
  const int KMAX=40; // kmax abort — driver səviyyəsində real cap sonradan
  // memoized est: per top-level-call cache. key = v*32+depth (depth<=4)
  // est yalnız residency snapshot-ında hesablanır — emission arasında cache təmizlənir
  vector<int> memoE(n*20,-2); // -2 = untouched; stride 20 covers depth 0..16 without collision/OOB
  std::function<int(int,int)> est=[&](int v,int depth)->int{
    if(where[v]>=0)return 0;
    if(v<s0||!comp[v]||instk[v]||depth<0)return INF;
    int key=v*20+depth;
    if(memoE[key]!=-2)return memoE[key];
    int best=INF;
    for(int jj=0;jj<(int)R[v].size();jj++){
      Rec&r=R[v][jj];
      if(r.a==v||r.b==v)continue; // self-guard
      int ca=(where[r.a]>=0)?0:((r.a<s0||!comp[r.a]||instk[r.a]||depth==0)?INF:est(r.a,depth-1));
      int cb=(where[r.b]>=0)?0:((r.b<s0||!comp[r.b]||instk[r.b]||depth==0)?INF:est(r.b,depth-1));
      if(ca>=INF||cb>=INF)continue;
      long c=1L+ca+cb;if(c<best)best=(int)c;
    }
    memoE[key]=best;
    return best;
  };
  auto memoClear=[&](){fill(memoE.begin(),memoE.end(),-2);};
  auto evict=[&]()->int{
    int bv=-1;long long bk=-(1LL<<50);int bc=INF;
    memoClear();
    for(int vv=s0;vv<n;vv++){
      if(where[vv]<0||pin[vv]||!comp[vv])continue;
      int nu=nuse(vv);
      // true recompute cost: scan recipes, operand costs via est (residency-aware).
      // NB: est(vv,.) itself is useless here — it returns 0 for every resident candidate.
      int ec=INF;
      for(int jj=0;jj<(int)R[vv].size();jj++){Rec&r=R[vv][jj];
        if(r.a==vv||r.b==vv)continue;
        int ca=(where[r.a]>=0)?0:est(r.a,8);
        int cb=(where[r.b]>=0)?0:est(r.b,8);
        if(ca<INF&&cb<INF){long cc=1L+ca+cb;if(cc<ec)ec=(int)cc;}}
      if(ec>=INF)continue;
      // recompute-cost primary (every eviction of a live value costs ec eventually),
      // Belady distance as tiebreak. long long: win32 long is 32-bit.
      long long key=(long long)nu-(long long)ec*10000;
      if(key>bk){bk=key;bv=vv;bc=ec;}
    }
    if(bv<0)return -1;
    int d=where[bv];where[bv]=-1;
    return d;
  };
  auto release=[&](int v){
    // opus-spec: starts da dead olanda azad — sonrasında recompute mümkün deyil (est/remat reject)
    if(where[v]>=0&&pin[v]==0&&(v<s0?(nuse(v)>=INF):deadNow(v))){frR.push_back(where[v]);where[v]=-1;}
  };
  auto pickDst=[&](int a,int b)->int{
    for(int o:{a,b})if(o>=s0&&where[o]>=0&&pin[o]==0&&deadNow(o))return where[o];
    if(!frR.empty()){int d=frR.back();frR.pop_back();return d;}
    return evict();
  };
  std::function<bool(int,int)> remat=[&](int v,int depth)->bool{
    if(where[v]>=0)return true;
    if(v<s0||!comp[v]||depth<0||instk[v])return false;
    if(k>=KMAX)return false;
    memoClear();
    int bj=-1;long be=INF;
    for(int jj=0;jj<(int)R[v].size();jj++){
      Rec&r=R[v][jj];
      if(r.a==v||r.b==v)continue;
      int ca=(where[r.a]>=0)?0:est(r.a,depth-1);
      int cb=(where[r.b]>=0)?0:est(r.b,depth-1);
      if(ca>=INF||cb>=INF)continue;
      long c=1L+ca+cb;if(c<be){be=c;bj=jj;}
    }
    if(bj<0){if(depth>=3)fprintf(stderr,"nr v=%d comp=%d wh=%d nR=%d\n",v,comp[v],where[v],(int)R[v].size());return false;}
    Rec r=R[v][bj];
    instk[v]=1;pin[r.a]++;pin[r.b]++;
    bool okk=true;
    int o1=r.a,o2=r.b;
    memoClear();
    if(est(r.b,depth-1)>est(r.a,depth-1)){o1=r.b;o2=r.a;}
    for(int o:{o1,o2}){
      if(where[o]<0){if(!remat(o,depth-1)){okk=false;break;}}
    }
    pin[r.a]--;pin[r.b]--;
    if(!okk){instk[v]=0;return false;}
    int ra=where[r.a],rb=where[r.b];
    int d=pickDst(r.a,r.b);
    if(d<0){instk[v]=0;return false;}
    snprintf(tmp,sizeof(tmp)," %c %d %d %d",r.op,ra,rb,d);out+=tmp;
    k++;
    for(int o:{r.a,r.b})if(where[o]==d)where[o]=-1;
    release(r.a);release(r.b);
    where[v]=d;instk[v]=0;
    return true;
  };
  memoClear();
  for(int t=0;t<m;t++){
    if(k>KMAX){badflag=2;break;}
    int u=ord[t];Rec r=R[u][rc[u]];
    if(where[u]>=0){ // already resident from an earlier recompute — the defining use never happens
      while(up[r.a]<(int)uses[r.a].size()&&uses[r.a][up[r.a]]<=t)up[r.a]++;
      while(up[r.b]<(int)uses[r.b].size()&&uses[r.b][up[r.b]]<=t)up[r.b]++;
      comp[u]=1;continue;}
    pin[r.a]++;pin[r.b]++;
    int o1=r.a,o2=r.b;
    memoClear();
    if(est(r.b,3)>est(r.a,3)){o1=r.b;o2=r.a;}
    bool okk=true;
    for(int o:{o1,o2}){
      if(where[o]<0){if(!remat(o,16)){okk=false;break;}}
    }
    if(!okk){badflag=1;break;}
    while(up[r.a]<(int)uses[r.a].size()&&uses[r.a][up[r.a]]<=t)up[r.a]++;
    while(up[r.b]<(int)uses[r.b].size()&&uses[r.b][up[r.b]]<=t)up[r.b]++;
    pin[r.a]--;pin[r.b]--;
    int ra=where[r.a],rb=where[r.b];
    int d=pickDst(r.a,r.b);
    if(d<0){badflag=3;break;}
    snprintf(tmp,sizeof(tmp)," %c %d %d %d",r.op,ra,rb,d);out+=tmp;
    for(int o:{r.a,r.b})if(where[o]==d)where[o]=-1;
    release(r.a);release(r.b);
    where[u]=d;comp[u]=1;
    if(deadNow(u)){frR.push_back(d);where[u]=-1;}
  }
  if(badflag){fprintf(stderr,"bf=%d k=%d\n",badflag,k);printf("F %s %d %d %.2f\n",id.c_str(),m,bestpk,now()-t0);fflush(stdout);continue;}
  printf("P %s %d %d %.2f |%s\n",id.c_str(),m,bestpk,now()-t0,out.c_str());
  fflush(stdout);continue;}}
}
