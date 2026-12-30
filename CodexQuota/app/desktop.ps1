$ErrorActionPreference='Stop'
[Console]::OutputEncoding=[Text.Encoding]::UTF8
Add-Type -AssemblyName UIAutomationClient
Add-Type -AssemblyName UIAutomationTypes
Add-Type -TypeDefinition 'using System; using System.Runtime.InteropServices; public static class QuotaWindow { [DllImport("user32.dll")] public static extern IntPtr GetForegroundWindow(); }'
$a=[Windows.Automation.AutomationElement]
$t=[Windows.Automation.TreeScope]
$ct=[Windows.Automation.ControlType]
function byProp($k,$v) { New-Object Windows.Automation.PropertyCondition($k,$v) }
$docCond=byProp $a::AutomationIdProperty 'RootWebArea'
$editCond=byProp $a::ControlTypeProperty $ct::Edit
$buttonCond=byProp $a::ControlTypeProperty $ct::Button
function hashKey([string]$s) {
  $sha=[Security.Cryptography.SHA256]::Create()
  try { [BitConverter]::ToString($sha.ComputeHash([Text.Encoding]::UTF8.GetBytes($s))).Replace('-','') } finally {$sha.Dispose()}
}
function getChat($req) {
  $hwnd=[IntPtr][long]$req.h
  $window=$a::FromHandle($hwnd)
  $proc=Get-Process -Id $window.Current.ProcessId
  if($proc.ProcessName -notin 'ChatGPT','Codex'){throw 'host'}
  $docs=$window.FindAll($t::Descendants,$docCond)
  if($docs.Count -ne 1){throw 'document'}
  $doc=$docs[0]
  $title=$doc.Current.Name.Trim()
  if(!$title -or $title -match '^(新聊天|新对话|新会话|新线程|新任务|New (chat|thread|task)|ChatGPT|Codex)$'){throw 'empty'}
  $eds=@($doc.FindAll($t::Descendants,$editCond)|Where-Object {$_.Current.ClassName -match '(^| )ProseMirror( |$)' -and !$_.Current.IsOffscreen})
  if($eds.Count -ne 1){throw 'editor'}
  $ed=$eds[0]
  $parent=[Windows.Automation.TreeWalker]::ControlViewWalker.GetParent($ed)
  $buttons=@($parent.FindAll($t::Descendants,$buttonCond)|Where-Object {!$_.Current.IsOffscreen})
  $names=@($buttons|ForEach-Object {$_.Current.Name})
  $model=($names|Where-Object {$_ -match '^GPT-[a-zA-Z0-9.-]+'}|Select-Object -First 1)
  if(!$model){throw 'model'}
  $model=($model -split '\s{2,}|\u00a0')[0].Trim().ToLowerInvariant() -replace ' +','-'
  $rid=($ed.GetRuntimeId() -join '.')
  $id=hashKey "$hwnd|$($proc.StartTime.Ticks)|$title|$rid"
  if($req.key -and $id -cne $req.key){throw 'changed'}
  $vp=$ed.GetCurrentPattern([Windows.Automation.ValuePattern]::Pattern)
  $busy=@($names|Where-Object {$_ -match '^(停止|引导|排队|取消生成|中断|Stop|Steer|Queue)'}).Count -gt 0
  $attached=@($names|Where-Object {$_ -match '移除|删除附件|Remove|清除附件|取消引用'}).Count -gt 0
  $val=$vp.Current.Value
  $safe=($ed.Current.IsEnabled -and !$vp.Current.IsReadOnly -and !$attached -and !$busy -and $val.Trim().Length -eq 0)
  $meta=@{key=$id;model=$model;busy=$busy;safe=$safe}
  return @{meta=$meta;editor=$ed;vp=$vp;doc=$doc;buttons=$buttons;title=$title;value=$val;attached=$attached}
}
function foreground($req) {
 if([QuotaWindow]::GetForegroundWindow().ToInt64() -ne [long]$req.h){throw 'foreground'}
}
function doWork($req){
 $c=getChat $req
 $res=$c.meta
 if($req.op -eq 'peek'){return $res}
 if(!$req.key -or $res.model -ne $req.model){throw 'changed'}
 if($req.op -eq 'read'){
  $tag=[string]$req.tag
  if($tag -notmatch '^Q[A-F0-9]{12}$'){throw 'tag'}
  $text=$c.doc.GetCurrentPattern([Windows.Automation.TextPattern]::Pattern).DocumentRange.GetText(-1)
  $i=$text.LastIndexOf($tag+'A:')
  if($i -ge 0){
    $j=$text.IndexOf($tag+'END',$i)
    if($j -gt $i -and $j-$i -lt 14000){
      $block=$text.Substring($i,$j-$i+$tag.Length+3)
      if(($block.Replace($tag,'') -match '^[ABCEND:\d\s,，;；.、]+$')){$res.answer=$block}
    }
  }
  return $res
 }
 if($req.op -ne 'send'){throw 'op'}
 foreground $req
 if(!$res.safe){throw 'draft'}
 $msg=[string]$req.message
 if($msg.Length -gt 2000 -or !$msg.StartsWith('【本会话数字指纹测试】')){throw 'invalid'}
 if($c.doc.Current.Name.Trim() -cne $c.title -or $c.vp.Current.Value.Trim()){throw 'changed'}
 $c.vp.SetValue($msg)
 for($i=0;$i -lt 8;$i++){
  Start-Sleep -Milliseconds 180
  foreground $req
  $next=getChat $req
  if($next.meta.model -ne $req.model -or $next.meta.busy -or $next.attached){throw 'changed'}
  if($next.value.Trim() -cne $msg){throw 'input'}
  $send=@($next.buttons|Where-Object {$_.Current.Name -match '^(发送|发送消息|提交|提交消息|Send|Send message|Submit)(\s*[\(（].*)?$' -and $_.Current.IsEnabled})
  if($send.Count -eq 1){
    $invoke=$send[0].GetCurrentPattern([Windows.Automation.InvokePattern]::Pattern)
    foreground $req
    if($next.doc.Current.Name.Trim() -cne $c.title -or $next.vp.Current.Value.Trim() -cne $msg -or $send[0].Current.Name -notmatch '^(发送|提交|Send|Submit)'){throw 'changed'}
    $invoke.Invoke()
    $res.sent=$true
    return $res
  }
 }
 throw 'button'
}
while($null -ne ($line=[Console]::ReadLine())){
 try{$req=$line|ConvertFrom-Json; $result=doWork $req}
 catch{$reason=$_.Exception.Message;if($reason -notmatch '^[a-z]+$'){$reason='unavailable'};$result=@{error=$reason}}
 [Console]::WriteLine(($result|ConvertTo-Json -Compress -Depth 3))
}
