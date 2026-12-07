"""English / Japanese switch for the reception page (quest_launcher.py).

The English source text is the key. A string with no entry is shown in English, so a missing translation never breaks a page.
  * JA     exact English text -> Japanese
  * RULES  sentences that carry a value (a count, a label, a nested message): regex -> template with {0}, {1}, ... Each captured group is
           translated again, and a group of "a / b / c" is translated piece by piece.
  * translate_html(body)  translates the text nodes of a finished page (not <style> or <script>).
  * t(text) / tf(template, **values)  for text that is assembled in the code (the confirmation pages' warnings contain markup).

Check coverage with `python3 scripts/teleop/i18n_check.py`.
"""
import contextvars
import html
import re

LANGS = ("en", "ja")
DEFAULT_LANG = "en"
_lang = contextvars.ContextVar("g1tc_lang", default=DEFAULT_LANG)


def set_lang(lang: str) -> None:
    _lang.set(lang if lang in LANGS else DEFAULT_LANG)


def get_lang() -> str:
    return _lang.get()


def pick_lang(cookie: str | None, accept_language: str | None) -> str:
    """Cookie first, then the browser's preference (the first listed language), then English."""
    if cookie in LANGS:
        return cookie
    first = (accept_language or "").split(",")[0].strip().lower()
    return "ja" if first.startswith("ja") else DEFAULT_LANG


JA = {
    # ---- page chrome
    "Teleop launcher": "テレオペ ランチャー",
    "Confirm": "確認",
    "Back": "戻る",
    "Unavailable": "利用不可",
    "Loading": "読み込み中",
    "Control page (8012): teleop is not running": "操作ページ (8012): テレオペは起動していません",
    "Teleop stopped": "テレオペ停止中",
    "Standalone gripper running (started from a terminal)": "グリッパー単独で実行中（ターミナルから起動）",
    "Teleop": "テレオペ",
    "G1 state and mode": "G1 の状態とモード",
    "Gripper inspection / init": "グリッパーの点検・初期化",
    # ---- teleop kinds, stock controller, modes
    "Arm only": "腕のみ",
    "Arm + walking": "腕 + 歩行",
    "Gripper only": "グリッパーのみ",
    "Gripper only running": "グリッパーのみ実行中",
    "Teleop is not running": "テレオペは実行していません",
    "Choose the arm and/or gripper (walking needs the arm)": "腕かグリッパーを選んでください（歩行は腕が必要です）",
    "Starts the control page (8012) for the grippers only. The arms and legs are not touched. The trigger opens/closes the gripper.":
        "グリッパーだけの操作ページ（8012）を起動します。腕と脚には触れません。トリガーでグリッパーを開閉します。",
    "Parts to start": "開始する部分",
    "Walking (needs the arm)": "歩行（腕が必要）",
    "Arm + gripper": "腕 + グリッパー",
    "Arm + gripper + walking": "腕 + グリッパー + 歩行",
    "Arm + gripper (hanging)": "腕 + グリッパー（吊り下げ）",
    "Not checked": "未確認",
    "Stopped (debug mode)": "停止中（デバッグモード）",
    "Undetermined": "判定できません",
    "Debug mode": "デバッグモード",
    "Zero torque": "ゼロトルク",
    "Zero-torque mode": "ゼロトルクモード",
    "Damping": "ダンピング",
    "Squat": "しゃがみ",
    "Sit": "座る",
    "Ready mode (lock stand)": "レディモード（立位ロック）",
    "Starting up": "起動中",
    "Motion control": "モーション制御",
    "Regular mode": "通常モード",
    "Getting up": "起き上がり中",
    "Squat <-> stand up": "しゃがむ <-> 立つ",
    "Running mode": "走行モード",
    "Upright": "直立",
    "Limp": "脱力",
    "Standing": "直立",
    "no stock command (debug mode or stopped)": "純正の指令なし（デバッグモードまたは停止中）",
    "Monitor data is stale": "モニターのデータが古い",
    # ---- section labels
    "Log": "ログ",
    "Output": "出力",
    "Arm motors": "腕のモーター",
    "Switch mode": "モード切替",
    "Tests": "テスト",
    "Arm": "腕",
    "Gripper": "グリッパー",
    "Start": "開始",
    "Left arm": "左腕",
    "Right arm": "右腕",
    "Legs/waist": "脚・腰",
    "All 15 OK": "15 個すべて正常",
    "No motor data": "モーターのデータなし",
    "To confirmation page": "確認ページへ",
    # ---- teleop card
    "Stop (return arms, then exit)": "停止（腕を戻してから終了）",
    "Stopped": "停止中",
    "In pass-through, the arms follow only while the middle finger is gripped, and the trigger opens/closes the gripper. Left stick moves "
    "forward/back/sideways, right stick turns (it does not walk unless a stick is touched). Can only be started while G1 is standing under the stock motion controller.":
        "パススルー中は、中指を握っている間だけ腕が追従し、トリガーでグリッパーを開閉します。左スティックで前後左右に移動、右スティックで旋回します"
        "（スティックに触れない限り歩きません）。G1 が純正モーションコントローラで立っているときだけ開始できます。",
    "In pass-through, the arms follow only while the middle finger is gripped, and the trigger opens/closes the gripper. Left stick moves "
    "forward/back/sideways, right stick turns (it does not walk unless a stick is touched). Can only be started while G1 is standing under the stock motion controller "
    "(the stock controller is not running now; stand it up with the remote).":
        "パススルー中は、中指を握っている間だけ腕が追従し、トリガーでグリッパーを開閉します。左スティックで前後左右に移動、右スティックで旋回します"
        "（スティックに触れない限り歩きません）。G1 が純正モーションコントローラで立っているときだけ開始できます"
        "（いまは純正コントローラが動いていません。リモコンで立たせてください）。",
    # ---- G1 card
    "The SDK has no command to restart an individual motor. Teleop keeps sending \"enable\" to all motors, so a motor stopped by protection "
    "recovers once the cause (e.g. temperature) clears. If it does not, end teleop, press Damping below, then stand it up again with the remote. "
    "If the temperature is high, let it rest.":
        "SDK には個別のモーターを再起動する命令がありません。テレオペは全モーターに「有効化」を送り続けるので、保護で止まったモーターは"
        "原因（温度など）が解消すれば復帰します。復帰しない場合は、テレオペを終了し、下のダンピングを押してから、リモコンでもう一度立たせてください。"
        "温度が高いときは休ませてください。",
    "To regular mode": "通常モードへ",
    "Ready mode -> regular, automatically (to confirmation page)": "レディモード -> 通常モードを自動で実行（確認ページへ）",
    "While teleop (3) is running, only damping can be switched to. Damping can be pressed without confirmation (emergency use).":
        "テレオペ (3) の実行中は、ダンピングにしか切り替えられません。ダンピングは確認なしで押せます（緊急用）。",
    "Damping mode": "ダンピングモード",
    "Relaxes slowly and goes limp (emergency use; works even during teleop)": "ゆっくり脱力します（緊急用。テレオペ中でも使えます）",
    "Ready mode (stand up; remote L2+Up)": "レディモード（立たせる。リモコン L2+上）",
    "Extends the legs and stands. Support with the harness so the feet just touch the floor":
        "脚を伸ばして立ちます。足がちょうど床に触れる高さに、吊り具で支えてください",
    "Squat <-> Stand up": "しゃがむ <-> 立つ",
    "Toggles between squatting and standing": "しゃがみと立位を切り替えます",
    "Regular mode (remote R1+X)": "通常モード（リモコン R1+X）",
    "Enters regular mode from standing in ready mode (this unit does not enter via 500)":
        "レディモードで立った状態から通常モードに入ります（この機体は 500 経由では入りません）",
    "Goes to a seated posture": "座った姿勢にします",
    "Get up from lying": "寝た状態から起き上がる",
    "Gets up from a lying state": "寝た状態から起き上がります",
    "The whole body goes completely limp. It falls without support": "全身が完全に脱力します。支えがないと倒れます",
    # ---- gripper card
    "Inspect: both hands": "点検: 両手",
    "Restarts the hand server, detects, and reads angle, temperature, and MError. No motion":
        "ハンドサーバーを再起動し、検出して、角度・温度・MError を読みます。動きません",
    "Strength (same as teleop \"grip force\")": "強さ（テレオペの「握る力」と同じ）",
    "Speed (same as teleop \"speed\")": "速さ（テレオペの「速さ」と同じ）",
    "Weak": "弱",
    "Medium": "中",
    "Strong": "強",
    "Open/close test: both hands": "開閉テスト: 両手",
    "Grasp test: both hands": "把持テスト: 両手",
    "Calibrate: both hands": "キャリブレーション: 両手",
    "Close by hand and write the zero point (to confirmation page)": "手で閉じてゼロ点を書き込む（確認ページへ）",
    "Not run": "未実行",
    "Unavailable while teleop (3) is running (two hand servers cannot run at once).":
        "テレオペ (3) の実行中は使えません（ハンドサーバーは 2 つ同時に動かせません）。",
    "If it does not move: inspect -> (if there is an MError, power-cycle the 24 V) -> open/close test. Calibrate only if the fully-closed position is off.":
        "動かないとき: 点検 ->（MError があれば 24 V を入れ直す）-> 開閉テスト。全閉の位置がずれているときだけキャリブレーションします。",
    "Log (torque, temperature, angle, etc., 100 Hz):": "ログ（トルク・温度・角度など、100 Hz）:",
    "on": "オン",
    "off": "オフ",
    "Inspect (detect and read state; no motion)": "点検（検出して状態を読む。動かない）",
    "Open/close test (close -> open -> close; ends closed)": "開閉テスト（閉 -> 開 -> 閉。閉じて終わる）",
    "Grasp test (grip an object, hold, then open)": "把持テスト（物をつかみ、保持してから開く）",
    "Calibrate (write zero point)": "キャリブレーション（ゼロ点を書き込む）",
    "Both hands": "両手",
    "Right (CH1)": "右 (CH1)",
    "Left (CH2)": "左 (CH2)",
    # ---- confirmation page: buttons, checks
    "Confirmed. Start": "確認した。開始",
    "Confirmed. Switch": "確認した。切り替える",
    "Confirmed. Restore the stock motion controller": "確認した。純正モーションコントローラを復帰する",
    "Confirmed. Stop it (to debug mode)": "確認した。停止する（デバッグモードへ）",
    "No hands, objects, or cables between or around the gripper fingers": "グリッパーの指の間や周りに、手・物・ケーブルがない",
    "G1's arms are not moving (teleop is stopped). Only the gripper opens and closes": "G1 の腕は動かない（テレオペは停止中）。グリッパーだけが開閉する",
    "An object to grip is ready (the gripper opens fully at start; put it between the fingers and support it during the 3 s wait)":
        "つかむ物を用意した（開始時にグリッパーが全開になる。3 秒の待ち時間に指の間へ入れ、手で支える）",
    "Keep your own fingers out from between the fingers and their range of motion (hold the object by its edge)":
        "自分の指を、グリッパーの指の間と可動範囲に入れない（物は端を持つ）",
    "G1's arms are not moving (teleop is stopped)": "G1 の腕は動かない（テレオペは停止中）",
    "Hold the gripper fully closed by hand and keep pressing (if not fully closed, the zero point and the open/close range will be off)":
        "グリッパーを手で全閉にして押さえ続ける（全閉でないと、ゼロ点と開閉の範囲がずれる）",
    "Both hands are held fully closed (written one after the other; two people holding is safest)":
        "両手とも全閉にしている（順番に書き込む。2 人で持つのが最も安全）",
    "When done, let go and check the range with the open/close test": "終わったら手を離し、開閉テストで範囲を確認する",
    "G1 is supported by a harness or stand (it will not fall when limp; with a harness, the straps are taut and bear its weight)":
        "G1 を吊り具またはスタンドで支えている（脱力しても倒れない。吊り具なら、ベルトが張って体重を受けている）",
    "No people or objects within reach of the arms and legs": "腕と脚の届く範囲に、人も物もない",
    "A safety person holds the remote and is in a position to cut power immediately": "安全係がリモコンを持ち、すぐに電源を切れる位置にいる",
    "G1 is standing under the stock motion controller (remote: ready state -> Regular mode R1+X). Arms do not move while damping. Keep the harness on for the first test":
        "G1 が純正モーションコントローラで立っている（リモコン: レディ状態 -> 通常モード R1+X）。ダンピング中は腕が動かない。最初の試験では吊り具を付けたままにする",
    "No people or objects within reach of the arms": "腕の届く範囲に、人も物もない",
    "G1 is standing under the stock motion controller (Regular mode)": "G1 が純正モーションコントローラ（通常モード）で立っている",
    "The harness is removed (it would snag when walking). No people or objects within 2 m, and the floor is flat":
        "吊り具を外している（歩くと引っ掛かる）。2 m 以内に人も物もなく、床は平らである",
    "A safety person holds the remote and can stop immediately with damping (a software stop does not meet safety standards)":
        "安全係がリモコンを持ち、ダンピングですぐに止められる（ソフトウェアの停止は安全基準を満たさない）",
    "G1 is hanging from a harness (feet off the floor, or fixed in a seated posture)": "G1 が吊り具で吊られている（足が床から離れている、または座った姿勢で固定されている）",
    # ---- confirmation page: titles and warnings
    "Confirm before starting arm + gripper (hanging)": "開始前の確認: 腕 + グリッパー（吊り下げ）",
    "Confirm before restoring the stock motion controller": "復帰前の確認: 純正モーションコントローラ",
    "Confirm before stopping the stock motion controller": "停止前の確認: 純正モーションコントローラ",
    "The stock motion controller keeps G1 standing while teleop takes over the arms, and <b>G1 walks: left stick for forward/back/sideways (up to 0.3 m/s), "
    "right stick for turning (up to 0.3 rad/s)</b>. The harness is removed, so there is a risk of falling. Releasing the sticks stops it. If Quest data is interrupted for 0.3 s, it pauses and stops walking. "
    "To stop reliably, the safety person puts it into damping with the remote.":
        "純正モーションコントローラが G1 を立たせたまま、テレオペが腕を引き継ぎます。<b>G1 は歩きます: 左スティックで前後左右（最大 0.3 m/s）、"
        "右スティックで旋回（最大 0.3 rad/s）</b>。吊り具を外すので、転倒の危険があります。スティックを離すと止まります。Quest のデータが 0.3 秒途切れると、一時停止して歩行を止めます。"
        "確実に止めるには、安全係がリモコンでダンピングにします。",
    "The stock motion controller keeps handling the legs and balance while teleop takes over only the arms (rt/arm_sdk). G1 stays standing, "
    "and the remote still works. rt/arm_sdk works while standing but <b>not while damping</b>, so stand it up before starting. "
    "Moving the arms fast can make the body sway from the reaction.":
        "純正モーションコントローラが脚とバランスを担当したまま、テレオペは腕だけを引き継ぎます（rt/arm_sdk）。G1 は立ったままで、"
        "リモコンも使えます。rt/arm_sdk は立っているときは働きますが、<b>ダンピング中は働きません</b>。開始前に立たせてください。"
        "腕を速く動かすと、反動で体が揺れることがあります。",
    "After confirming debug mode, teleop starts within seconds; <b>the legs and waist lock in place and both arms move slowly to the zero pose</b>.":
        "デバッグモードを確認すると、数秒でテレオペが始まります。<b>脚と腰は固定され、両腕はゆっくりゼロ姿勢へ動きます</b>。",
    " In pass-through, the arms follow only while the middle finger is gripped, and the trigger opens/closes the gripper.":
        "パススルー中は、中指を握っている間だけ腕が追従し、トリガーでグリッパーを開閉します。",
    "Restores Unitree's stock motion controller (internal name ai). The posture may change at the moment it returns. Whether this restores correctly is unverified.":
        "Unitree の純正モーションコントローラ（内部名 ai）を復帰させます。復帰の瞬間に姿勢が変わることがあります。正しく復帰するかは未確認です。",
    "Stops Unitree's stock motion controller (internal name ai) and enters debug mode. <b>Balance control stops and the whole body goes limp.</b>":
        "Unitree の純正モーションコントローラ（内部名 ai）を停止し、デバッグモードに入ります。<b>バランス制御が止まり、全身が脱力します。</b>",
    "Sends ready mode (stand up, FSM 4) then regular mode (FSM 501) in order (same as remote L2+Up -> R1+X). "
    "From zero torque, damping is inserted first. The legs move a lot while standing up. If it does not stand, it stops partway":
        "レディモード（立たせる、FSM 4）、続けて通常モード（FSM 501）を順に送ります（リモコンの L2+上 -> R1+X と同じ）。"
        "ゼロトルクからのときは、先にダンピングを挟みます。立ち上がるとき脚が大きく動きます。立てなければ途中で止まります",
    ". G1's whole-body behavior will change.": "。G1 の全身の動きが変わります。",
    "Restarts the hand server, then the gripper <b>opens fully -> waits 3 s (put an object between the fingers and support it) -> closes at {speed}</b>. "
    "After contact, it squeezes only up to {push} from the contact angle (strength {strength}). "
    "<b>It holds for 5 s and then opens</b>, so take the object then. "
    "If the temperature reaches 70 C or an MError appears, it opens immediately and aborts. Torque, temperature, angle, etc. are all saved to a CSV, with a link in (2). About 15 s in total.":
        "ハンドサーバーを再起動し、グリッパーが<b>全開 -> 3 秒待つ（指の間に物を入れて支える）-> {speed} で閉じます</b>。"
        "接触後は、接触した角度から {push} までしか押し込みません（強さ {strength}）。"
        "<b>5 秒保持してから開きます</b>。そのとき物を取ってください。"
        "温度が 70 C に達するか MError が出ると、すぐに開いて中止します。トルク・温度・角度などはすべて CSV に保存し、(2) にリンクを出します。全体で約 15 秒です。",
    "Restarts the hand server, then moves the gripper <b>fully closed -> fully open -> fully closed</b> at {speed_detail} (speed {speed}), ending closed. "
    "Strength is {strength} (command up to {push} beyond the measured angle). Weak is slower (about 1 rad/s; about 25 s in total). "
    "Nothing is sent to the arms. The hand server is stopped when it finishes.":
        "ハンドサーバーを再起動し、グリッパーを {speed_detail}（速さ {speed}）で<b>全閉 -> 全開 -> 全閉</b>と動かし、閉じて終わります。"
        "強さは {strength}（測った角度より最大 {push} 先まで指令）。「弱」はもっと遅くなります（約 1 rad/s、全体で約 25 秒）。"
        "腕には何も送りません。終わるとハンドサーバーを止めます。",
    "Does the same as the stock hand server's calibration (-c). <b>It writes the current angle to the motor as the zero point</b>. "
    "Press the grippers of <b>both hands</b> fully closed by hand (written right then left, one after the other). Writing takes a few seconds. When done, let go and check the range with the open/close test.":
        "純正ハンドサーバーのキャリブレーション（-c）と同じことをします。<b>現在の角度をゼロ点としてモーターに書き込みます</b>。"
        "<b>両手</b>のグリッパーを手で全閉に押さえてください（右、左の順に書き込みます）。書き込みには数秒かかります。終わったら手を離し、開閉テストで範囲を確認してください。",
    # ---- messages (toast)
    "Teleop is running. Stop it in (3) first": "テレオペが動いています。先に (3) で停止してください",
    "Teleop is running. Stop it in (3) before switching (only damping can be pressed now)":
        "テレオペが動いています。切り替える前に (3) で停止してください（いま押せるのはダンピングだけです）",
    "That combination cannot be used": "その組み合わせは使えません",
    "A gripper inspection/test is running. Wait until it finishes": "グリッパーの点検・テストを実行中です。終わるまで待ってください",
    "Teleop (3) or the standalone gripper is running. Stop it first (two hand servers cannot run at once)":
        "テレオペ (3) またはグリッパー単独が動いています。先に停止してください（ハンドサーバーは 2 つ同時に動かせません）",
    "Arm + gripper is running. Stop arm + gripper first, then restore": "腕 + グリッパーが動いています。先に停止してから復帰してください",
    "The standalone gripper main process is running. Stop it first (frees port 8012)": "グリッパー単独のメインプロセスが動いています。先に停止してください（ポート 8012 が空きます）",
    "A gripper inspection/test (2) is running. Wait until it finishes": "グリッパーの点検・テスト (2) を実行中です。終わるまで待ってください",
    "Arm + gripper is already starting": "腕 + グリッパーはすでに起動中です",
    "Port 8012 is used by another process. Stop it": "ポート 8012 を別のプロセスが使っています。停止してください",
    "Hanging (debug mode) start is not offered here. Start it from a terminal with launch_on_damping.py":
        "吊り下げ（デバッグモード）での開始は、ここでは提供していません。ターミナルから launch_on_damping.py で起動してください",
    "Arm + gripper (hanging): launcher started. In debug mode teleop starts within seconds and both arms move slowly to the zero pose":
        "腕 + グリッパー（吊り下げ）: ランチャーを起動しました。デバッグモードなら数秒でテレオペが始まり、両腕がゆっくりゼロ姿勢へ動きます",
    "Sent stop to teleop (arms return to the initial pose, then exit)": "テレオペに停止を送りました（腕が初期姿勢に戻ってから終了します）",
    "Teleop IPC is not responding": "テレオペの IPC が応答しません",
    "Exit confirmed": "終了を確認しました",
    "Did not finish in 30 s. The safety person stops it with the remote or cuts power": "30 秒以内に終わりませんでした。安全係がリモコンで止めるか、電源を切ってください",
    "Stopped the launcher waiting for damping": "ダンピング待ちのランチャーを止めました",
    "Arm + gripper is not running": "腕 + グリッパーは動いていません",
    "The main process is already running. Stop it first": "メインプロセスはすでに動いています。先に停止してください",
    "Arm + gripper is running. Stop arm + gripper first": "腕 + グリッパーが動いています。先に停止してください",
    "Port 8012 is used by another process (e.g. a main process started from a terminal). Stop it":
        "ポート 8012 を別のプロセスが使っています（例: ターミナルから起動したメインプロセス）。停止してください",
    "The main process is not running": "メインプロセスは動いていません",
    "Stopped (BRAKE applied)": "停止しました（ブレーキ済み）",
    "Stopped by SIGTERM": "SIGTERM で停止しました",
    "Force-killed (check BRAKE)": "強制終了しました（ブレーキを確認してください）",
    "dry-run (nothing sent to the hand)": "ドライラン（ハンドには何も送らない）",
    "live (the hand moves)": "実機（ハンドが動く）",
    "fake hand": "偽のハンド",
    "Stopped the stock motion controller (debug mode; the whole body is limp).": "純正モーションコントローラを停止しました（デバッグモード。全身が脱力しています）。",
    "Could not stop it (try L2+R2 on the remote).": "停止できませんでした（リモコンの L2+R2 を試してください）。",
    "Restored the stock motion controller.": "純正モーションコントローラを復帰しました。",
    "Could not restore it (power cycling is the sure way).": "復帰できませんでした（電源を入れ直すのが確実です）。",
}

SEP = " / "


RULES: list[tuple[re.Pattern, str]] = [(re.compile(p, re.S), out) for p, out in [
    (r"G1TC (.+)", "G1TC {0}"),
    (r"G1: (.+)", "G1: {0}"),
    (r"No monitor data \((.+)\)", "モニターのデータなし（{0}）"),
    (r"Open control page \(8012\) ->", "操作ページ (8012) を開く ->"),
    (r"Stock motion controller: (.+)", "純正モーションコントローラ: {0}"),
    (r"Running \((.+)\)", "実行中（{0}）"),
    (r"Waiting to start \((.+)\)", "開始待ち（{0}）"),
    (r"Teleop running: (.+)", "テレオペ実行中: {0}"),
    (r"Teleop waiting to start: (.+)", "テレオペ開始待ち: {0}"),
    (r"Start: (.+)", "開始: {0}"),
    (r"Motors (\d+)/29 OK", "モーター {0}/29 正常"),
    (r"Motors (\d+)/29", "モーター {0}/29"),
    (r"Motor fault: (.+)", "モーター異常: {0}"),
    (r"Down or faulty: (.+)", "停止または異常: {0}"),
    (r"Caution: (.+)", "注意: {0}"),
    (r"State reports (\d+)/s", "状態の受信 {0}/s"),
    (r"(on|off) (\S+) C", "{0} {1} C"),
    (r"Gripper: (OK|NG)", "グリッパー: {0}"),
    (r"Gripper: (.+) running", "グリッパー: {0} を実行中"),
    (r"Running: (.+)", "実行中: {0}"),
    (r"Strength (\S+) / speed (\S+) \(to confirmation page\)", "強さ {0} / 速さ {1}（確認ページへ）"),
    (r"(.+?) / (Both hands|Right \(CH1\)|Left \(CH2\)) / strength (\S+) / speed (\S+)", "{0} / {1} / 強さ {2} / 速さ {3}"),
    (r"(.+?) / (Both hands|Right \(CH1\)|Left \(CH2\))", "{0} / {1}"),
    (r"([\d.]+) rad/s \(2\.0 on a limit-2\.0 build\)", "{0} rad/s（上限 2.0 のビルドでは 2.0）"),
    (r"([\d.]+) rad/s", "{0} rad/s"),
    (r"([\d.]+) rad, about ([\d.]+) Nm", "{0} rad、約 {1} Nm"),
    (r"([\d.]+) rad/s, about ([\d.]+) s per round trip", "{0} rad/s、往復で約 {1} 秒"),
    (r"([\d.]+) rad/s \(2\.0 on a limit-2\.0 build\), about ([\d.]+) s per round trip \(([\d.]+) s\)",
     "{0} rad/s（上限 2.0 のビルドでは 2.0）、往復で約 {1} 秒（{2} 秒）"),
    (r"Confirm before starting teleop \"(.+)\"", "開始前の確認: テレオペ「{0}」"),
    (r"Confirm before switching to \"(.+)\"", "切り替え前の確認:「{0}」"),
    (r"Confirm before gripper grasp test \((.+)\)", "把持テスト前の確認（{0}）"),
    (r"Confirm before gripper open/close test \((.+)\)", "開閉テスト前の確認（{0}）"),
    (r"Confirm before gripper calibration \((.+)\)", "キャリブレーション前の確認（{0}）"),
    # messages
    (r"Checks are missing, not (switching|starting|releasing|restoring): (.+)", "確認項目が未チェックのため実行しません: {1}"),
    (r"To regular mode: (.+)", "通常モードへ: {0}"),
    (r"did not finish in (\d+) s", "{0} 秒以内に終わりませんでした"),
    (r"no response \(code (-?\d+)\)", "応答なし（コード {0}）"),
    (r"Number (\d+) cannot be used for switching", "番号 {0} は切り替えに使えません"),
    (r"Mode switch \((.+?)\): (.+)", "モード切替（{0}）: {1}"),
    (r"Gripper: started (.+) \(result shows in \(2\)\)", "グリッパー: {0} を開始しました（結果は (2) に出ます）"),
    (r"mode_check did not finish in (\d+) s", "mode_check が {0} 秒以内に終わりませんでした"),
    (r"(Stopped the stock motion controller \(debug mode; the whole body is limp\)\.|Could not stop it \(try L2\+R2 on the remote\)\.|"
     r"Restored the stock motion controller\.|Could not restore it \(power cycling is the sure way\)\.) Now: (.+)", "{0} いま: {1}"),
    (r"Teleop can only be used while standing under the stock motion controller \(now: (.+)\)\. Stand it up with the remote first",
     "テレオペは、純正モーションコントローラで立っているときだけ使えます（いま: {0}）。先にリモコンで立たせてください"),
    (r"Not started: (.+)", "開始しませんでした: {0}"),
    (r"The standalone gripper main process exited \(code (-?\d+)\)", "グリッパー単独のメインプロセスが終了しました（コード {0}）"),
    (r"launcher exited \(code (-?\d+)\)", "ランチャーが終了しました（コード {0}）"),
    (r"(.+): started\. Left stick moves forward/back/sideways, right stick turns",
     "{0}: 開始しました。左スティックで前後左右に移動、右スティックで旋回します"),
    (r"(.+): started\. The stock motion controller keeps it standing; only the arms are taken over",
     "{0}: 開始しました。立った状態は純正モーションコントローラが保ち、腕だけを引き継ぎます"),
    (r"Started \((.+)\)", "開始しました（{0}）"),
    (r"Gripper test strength: (\S+) \((.+)\)", "グリッパーテストの強さ: {0}（{1}）"),
    (r"Gripper test speed: (\S+) \((.+)\)", "グリッパーテストの速さ: {0}（{1}）"),
]]


def _translate(text: str):
    """Japanese for text, or None if there is no translation."""
    if text in JA:
        return JA[text]
    for rx, out in RULES:
        m = rx.fullmatch(text)
        if m:
            return out.format(*[_group(g) for g in m.groups()])
    return None


def _group(g: str) -> str:
    r = _translate(g)
    if r is not None:
        return r
    if SEP in g:
        return SEP.join(_group(p) for p in g.split(SEP))
    return g


def t(text: str) -> str:
    """Translate one string when the language is Japanese; otherwise return it unchanged."""
    if get_lang() != "ja" or not text:
        return text
    r = _translate(text)
    return text if r is None else r


def tf(template: str, **values) -> str:
    """Translate a template that has {name} fields, then fill it in. Values are used as given (translate them first if needed)."""
    return t(template).format(**values) if get_lang() == "ja" else template.format(**values)


_SKIP = re.compile(r"(<style.*?</style>|<script.*?</script>)", re.S)
_TEXT = re.compile(r">([^<>]+)<")


def _node(m: re.Match) -> str:
    raw = m.group(1)
    core = raw.strip()
    if not core:
        return m.group(0)
    r = _translate(html.unescape(core))
    if r is None:
        return m.group(0)
    lead = raw[:len(raw) - len(raw.lstrip())]
    trail = raw[len(raw.rstrip()):]
    return ">" + lead + html.escape(r, quote=False) + trail + "<"


def translate_html(body: str) -> str:
    """Translate the text nodes of a page (not <style> or <script>). English pages are returned untouched."""
    if get_lang() != "ja":
        return body
    return "".join(c if i % 2 else _TEXT.sub(_node, c) for i, c in enumerate(_SKIP.split(body)))
