"use strict";

(() => {
  const el = id => document.getElementById(id);
  const words = {
    en: {game:"Game",wallet:"Wallet",history:"History",profile:"Profile",yourMoney:"YOUR CREDITS",yourActivity:"YOUR ACTIVITY",yourAccount:"YOUR ACCOUNT",availableBalance:"Available balance",heldForWithdrawal:"Held for withdrawal",deposit:"Deposit",withdraw:"Withdraw",conversion:"1 credit = 1 birr.",recentTransfers:"Recent transfers",viewAll:"View all",refresh:"Refresh",games:"Games",transfers:"Transfers",creditActivity:"Credits",loadMore:"Load more",telegramId:"Telegram ID",contactNumber:"Phone number",phoneLabel:"Your mobile number",savePhone:"Save number",phoneSaved:"Phone number saved.",preferences:"Preferences",language:"Language",appearance:"Appearance",support:"Contact support",player:"Player",admin:"Administrator",owner:"Owner",practice:"Practice credits",practiceNote:"Practice credits cannot be withdrawn.",noGames:"Your games will appear here after you reserve a cartela.",noTransfers:"No transfers yet.",noActivity:"No credit activity yet.",unavailable:"History could not be loaded. Please refresh to try again.",registration:"Waiting for players",playing:"In progress",won:"You won",lost:"No win",refunded:"Refunded",entry:"Entry",prize:"Prize",refund:"Refund",cartelas:"Cartelas",stake:"Stake",pending:"Pending",processing:"Processing",approved:"Approved",paid:"Paid",rejected:"Rejected",welcome:"Welcome credits",release:"Cartela released",withdrawal_hold:"Withdrawal reserved",withdrawal_release:"Withdrawal returned",adjustment:"Balance update",withdrawal:"Withdrawal",transferReference:"Transfer reference"},
    am: {game:"ጨዋታ",wallet:"የገንዘብ ቦርሳ",history:"ታሪክ",profile:"የግል መረጃ",yourMoney:"የእርስዎ ክሬዲቶች",yourActivity:"የእርስዎ እንቅስቃሴ",yourAccount:"የእርስዎ ሂሳብ",availableBalance:"ለመጠቀም ያለ ሂሳብ",heldForWithdrawal:"ለወጪ የተያዘ",deposit:"ገቢ",withdraw:"ወጪ",conversion:"1 ክሬዲት = 1 ብር።",recentTransfers:"የቅርብ ዝውውሮች",viewAll:"ሁሉንም እይ",refresh:"አድስ",games:"ጨዋታዎች",transfers:"ዝውውሮች",creditActivity:"ክሬዲቶች",loadMore:"ተጨማሪ አሳይ",telegramId:"የቴሌግራም መለያ",contactNumber:"ስልክ ቁጥር",phoneLabel:"የእርስዎ ሞባይል ቁጥር",savePhone:"ቁጥሩን አስቀምጥ",phoneSaved:"ስልክ ቁጥሩ ተቀምጧል።",preferences:"ምርጫዎች",language:"ቋንቋ",appearance:"ገጽታ",support:"እርዳታ ያግኙ",player:"ተጫዋች",admin:"አስተዳዳሪ",owner:"ባለቤት",practice:"የሙከራ ክሬዲቶች",practiceNote:"የሙከራ ክሬዲቶችን ማውጣት አይቻልም።",noGames:"ካርቴላ ከመረጡ በኋላ ጨዋታዎችዎ እዚህ ይታያሉ።",noTransfers:"እስካሁን ዝውውር የለም።",noActivity:"እስካሁን የክሬዲት እንቅስቃሴ የለም።",unavailable:"ታሪኩን ማሳየት አልተቻለም። እባክዎ እንደገና ያድሱ።",registration:"ተጫዋቾችን በመጠባበቅ ላይ",playing:"በጨዋታ ላይ",won:"አሸንፈዋል",lost:"አላሸነፉም",refunded:"ተመልሷል",entry:"መግቢያ",prize:"ሽልማት",refund:"ተመላሽ",cartelas:"ካርቴላዎች",stake:"የመግቢያ መጠን",pending:"በመጠባበቅ ላይ",processing:"በሂደት ላይ",approved:"ጸድቋል",paid:"ተከፍሏል",rejected:"ተከልክሏል",welcome:"የመቀበያ ክሬዲት",release:"ካርቴላ ተለቋል",withdrawal_hold:"ለወጪ ተይዟል",withdrawal_release:"የተያዘ ክሬዲት ተመልሷል",adjustment:"የሂሳብ ለውጥ",withdrawal:"ወጪ",transferReference:"የዝውውር ቁጥር"}
  };
  words.en.invalidPhone="Enter a full Ethiopian mobile number (09…, 07… or +251…).";
  words.am.invalidPhone="ሙሉ የኢትዮጵያ ሞባይል ቁጥር (09…፣ 07… ወይም +251…) ያስገቡ።";
  const tr = key => words[language]?.[key] || words.en[key] || key;
  const node = (tag,text,className) => {const n=document.createElement(tag); if(text!==undefined)n.textContent=text; if(className)n.className=className; return n;};
  const date = stamp => new Date(stamp*1000).toLocaleString(language,{year:"numeric",month:"short",day:"numeric",hour:"2-digit",minute:"2-digit"});
  const validPages = ["game","wallet","history","profile"];
  const historyData = {};
  let activePage="game", historyTab=new URLSearchParams(location.search).get("view")==="transfers"?"transfers":"games", ready=false, walletData=null, walletLoading=false, walletError=false;
  let historyGeneration=0, profileGeneration=0, phoneDirty=false;

  function translate() {
    for(const n of document.querySelectorAll("[data-page-i18n]")) n.textContent=tr(n.dataset.pageI18n);
    el("profile-language").value=language;
    el("profile-theme").textContent=t(window.BingoTheme?.current==="dark"?"toLight":"toDark");
    renderIdentity(); renderWallet(); renderHistory();
  }
  function renderIdentity() {
    if(!snapshot) return;
    const user=snapshot.user;
    el("profile-name").textContent=user.name;
    el("profile-avatar").textContent=Array.from(user.name.trim())[0]?.toUpperCase()||"B";
    el("profile-telegram-id").textContent=user.telegram_id||"—";
    el("profile-role").textContent=tr(user.is_owner?"owner":user.is_admin?"admin":"player");
    el("profile-auto-toggle").setAttribute("aria-checked",String(user.automatic));
    el("profile-auto-toggle").setAttribute("aria-label",t("automatic"));
  }
  function transferRow(item) {
    const row=node("article",undefined,"player-history-row");
    const header=node("div",undefined,"history-row-heading");
    header.append(node("strong",tr(item.kind)),node("span",tr(item.status),"history-badge"));
    row.append(header,node("strong",`${credits(item.amount)} ${t("credits")}`,"history-amount"),node("small",date(item.created)));
    if(item.reference) row.append(node("p",`${tr("transferReference")}: ${item.reference}`));
    if(item.note) row.append(node("p",item.note,"muted"));
    return row;
  }
  function renderWallet() {
    if(!snapshot) return;
    const manual=config?.funds_mode==="manual";
    el("wallet-page-actions").hidden=!manual;
    el("page-wallet-balance").textContent=credits(walletData?.balance ?? snapshot.user.balance);
    el("page-wallet-held").textContent=manual&&!walletData?"—":credits(walletData?.held ?? "0");
    el("wallet-page-note").textContent=tr(manual?"conversion":"practiceNote");
    const root=el("page-wallet-recent");root.replaceChildren();
    const items=walletData?.requests?.slice(0,3)||[];
    for(const item of items)root.append(transferRow(item));
    if(!items.length)root.append(node("p",walletLoading?t("loading"):tr(walletError?"unavailable":"noTransfers"),"page-empty"));
  }
  async function loadWallet() {
    if(!snapshot||walletLoading)return;
    if(config?.funds_mode!=="manual"){walletData={balance:snapshot.user.balance,held:"0",requests:[]};renderWallet();return;}
    walletLoading=true;walletError=false;el("wallet-page-status").textContent=t("loading");renderWallet();
    try {walletData=await api("/api/wallet");el("wallet-page-status").textContent="";}
    catch(error){walletError=true;el("wallet-page-status").textContent=error.message;}
    finally {walletLoading=false;renderWallet();}
  }
  function renderHistory() {
    for(const button of document.querySelectorAll("[data-history-tab]")){const selected=button.dataset.historyTab===historyTab;button.setAttribute("aria-selected",String(selected));button.tabIndex=selected?0:-1;}
    const root=el("player-history-list");root.setAttribute("aria-labelledby","history-tab-"+historyTab);root.replaceChildren();
    const data=historyData[historyTab];
    for(const item of data?.items||[]) {
      if(historyTab==="transfers"){root.append(transferRow(item));continue;}
      const row=node("article",undefined,"player-history-row");
      if(historyTab==="games") {
        const header=node("div",undefined,"history-row-heading");header.append(node("strong",`${tr("stake")} ${credits(item.stake)}`),node("span",tr(item.outcome),"history-badge outcome-"+item.outcome));
        row.append(header,node("p",`${tr("cartelas")}: ${item.card_ids.join(", ")}`),node("p",`${tr("entry")}: ${credits(item.entry_total)} · ${tr(item.outcome==="refunded"?"refund":"prize")}: ${credits(item.outcome==="refunded"?item.refund:item.prize)} ${t("credits")}`));
        if(item.funds_mode==="practice")row.append(node("span",tr("practice"),"history-badge"));
      } else {
        const positive=creditNumber(item.amount)>0;
        row.append(node("strong",tr(words.en[item.reason]?item.reason:"adjustment")),node("strong",`${positive?"+":""}${credits(item.amount)} ${t("credits")}`,"history-amount "+(positive?"positive":"negative")));
      }
      row.append(node("small",date(item.created)));root.append(row);
    }
    if(!data?.items.length)root.append(node("p",data?.loading?t("loading"):data?.error?tr("unavailable"):tr(historyTab==="games"?"noGames":historyTab==="transfers"?"noTransfers":"noActivity"),"page-empty"));
    el("load-player-history").hidden=!data?.cursor;
    el("load-player-history").disabled=!!data?.loading;
  }
  async function loadHistory(reset=true) {
    if(!snapshot)return;
    const tab=historyTab;
    const old=historyData[tab];if(!reset&&(!old?.cursor||old.loading))return;
    const generation=++historyGeneration;
    const data=historyData[tab]=reset?{items:[],cursor:null,loading:true}:{...old,loading:true,error:false};
    el("history-page-status").textContent="";renderHistory();
    try {
      const result=await api(`/api/history/${tab}`+(!reset?"?before="+encodeURIComponent(data.cursor):""));
      if(generation!==historyGeneration)return;
      const seen=new Set(data.items.map(item=>String(item.id)));
      data.items.push(...result.items.filter(item=>!seen.has(String(item.id))));data.cursor=result.next_cursor;
    }catch(error){if(generation===historyGeneration){data.error=true;el("history-page-status").textContent=error.message;}}
    finally {if(generation===historyGeneration){data.loading=false;renderHistory();}}
  }
  async function loadProfile() {
    if(!snapshot)return;
    const generation=++profileGeneration;el("profile-page-status").textContent=t("loading");
    try {const value=await api("/api/profile");if(generation!==profileGeneration)return;if(!phoneDirty)el("profile-phone").value=value.phone?"+"+value.phone:"";el("profile-page-status").textContent="";}
    catch(error){if(generation===profileGeneration)el("profile-page-status").textContent=error.message;}
  }
  function showPage(name,push=false) {
    if(!validPages.includes(name))name="game";
    if(activePage!==name)for(const dialog of document.querySelectorAll("dialog[open]"))dialog.close();
    activePage=name;
    if(push&&location.hash!=="#"+name)history.pushState(null,"","#"+name);
    for(const panel of document.querySelectorAll("[data-page-panel]"))panel.hidden=panel.dataset.pagePanel!==name;
    for(const link of document.querySelectorAll("#bottom-nav [data-page]")) {
      if(link.dataset.page===name)link.setAttribute("aria-current","page");else link.removeAttribute("aria-current");
    }
    document.documentElement.scrollTop=0;document.body.scrollTop=0;
    if(push){const heading=el("page-"+name).querySelector("h1");heading.tabIndex=-1;heading.focus({preventScroll:true});}
    if(snapshot){if(name==="wallet")loadWallet();if(name==="history")loadHistory();if(name==="profile")loadProfile();}
    window.dispatchEvent(new CustomEvent("bingo:pagechange",{detail:{page:name}}));
  }
  for(const link of document.querySelectorAll("#bottom-nav [data-page],.brand[href='#game']"))link.addEventListener("click",event=>{event.preventDefault();showPage(link.dataset.page||"game",true);});
  for(const button of document.querySelectorAll("[data-history-tab]"))button.addEventListener("click",()=>{historyTab=button.dataset.historyTab;loadHistory();});
  for(const button of document.querySelectorAll("[data-history-tab]"))button.addEventListener("keydown",event=>{
    const tabs=[...document.querySelectorAll("[data-history-tab]")],index=tabs.indexOf(button);
    const next=event.key==="ArrowRight"?(index+1)%tabs.length:event.key==="ArrowLeft"?(index+tabs.length-1)%tabs.length:event.key==="Home"?0:event.key==="End"?tabs.length-1:null;
    if(next!==null){event.preventDefault();tabs[next].focus();tabs[next].click();}
  });
  for(const button of document.querySelectorAll("[data-history-link]"))button.addEventListener("click",()=>{historyTab=button.dataset.historyLink;showPage("history",true);});
  el("load-player-history").addEventListener("click",()=>loadHistory(false));
  el("refresh-player-history").addEventListener("click",()=>loadHistory());
  el("refresh-player-wallet").addEventListener("click",loadWallet);
  el("wallet-page-deposit").addEventListener("click",()=>window.BingoWalletUI.open("deposit"));
  el("wallet-page-withdraw").addEventListener("click",()=>window.BingoWalletUI.open("withdrawal"));
  el("profile-language").addEventListener("change",event=>setLanguage(event.target.value));
  el("profile-theme").addEventListener("click",()=>window.BingoTheme?.toggle());
  el("profile-auto-toggle").addEventListener("click",async()=>{
    if(!snapshot)return;const button=el("profile-auto-toggle");button.disabled=true;
    try{await action("automatic",{enabled:!snapshot.user.automatic});}finally{button.disabled=false;}
  });
  el("profile-phone").addEventListener("input",()=>{phoneDirty=true;});
  el("profile-phone-form").addEventListener("submit",async event=>{
    event.preventDefault();if(!snapshot)return;const button=el("save-profile-phone");button.disabled=true;el("profile-phone").disabled=true;++profileGeneration;el("profile-page-status").textContent=t("loading");
    try{const value=await api("/api/profile",{phone:el("profile-phone").value},"PUT");el("profile-phone").value="+"+value.phone;phoneDirty=false;el("profile-page-status").textContent=tr("phoneSaved");}
    catch(error){el("profile-page-status").textContent=error.code==="invalid_phone"?tr("invalidPhone"):error.message;}
    finally{button.disabled=false;el("profile-phone").disabled=false;}
  });
  window.addEventListener("popstate",()=>showPage(location.hash.slice(1)));
  window.addEventListener("hashchange",()=>showPage(location.hash.slice(1)));
  window.addEventListener("bingo:languagechange",translate);
  window.addEventListener("bingo:themechange",()=>{el("profile-theme").textContent=t(window.BingoTheme?.current==="dark"?"toLight":"toDark");});
  window.addEventListener("bingo:wallet",event=>{walletData=event.detail;renderWallet();if(activePage==="history")loadHistory();});
  window.addEventListener("bingo:state",()=>{
    renderIdentity();
    if(!ready){ready=true;if(activePage==="wallet")loadWallet();if(activePage==="history")loadHistory();if(activePage==="profile")loadProfile();}
    else if(activePage==="wallet"&&walletData&&snapshot.user.balance!==walletData.balance)loadWallet();
  });
  const initial=location.hash.slice(1)||(new URLSearchParams(location.search).get("view")==="withdrawal"?"wallet":"game");
  translate();showPage(initial);
})();
