"""基于原文证据抽取 10 项办事流程清单。

用法：
    python scripts/build_process_checklists.py --dry-run
    python scripts/build_process_checklists.py --only 缓考申请
    python scripts/build_process_checklists.py --apply-verified
    python scripts/build_process_checklists.py

脚本只使用数据库中的通知与现行有效政策条款，未在原文中出现的信息
一律保持“未在公开材料中找到”，禁止模型补全或猜测。
"""

from __future__ import annotations

import argparse
import asyncio
import json
import logging
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal

PROJECT_ROOT = Path(__file__).resolve().parents[1]
BACKEND_ROOT = PROJECT_ROOT / "backend"
if str(BACKEND_ROOT) not in sys.path:
    sys.path.insert(0, str(BACKEND_ROOT))

from sqlalchemy import select  # noqa: E402

from app.core.database import AsyncSessionLocal  # noqa: E402
from app.models.notice import NoticeSnapshot, ProcessChecklist  # noqa: E402
from app.models.policy import PolicyChunk, PolicyDocument  # noqa: E402
from app.services.ingestion.process_defaults import (  # noqa: E402
    CHECKLIST_KEYS,
    missing_checklist_template,
    normalize_checklist_fields,
)
from app.services.llm.deepseek import DeepSeekClient  # noqa: E402
from app.services.qa.service import PROCESS_KEYWORDS  # noqa: E402

logger = logging.getLogger("build_process_checklists")

MAX_EVIDENCE = 8
MAX_EVIDENCE_CHARS = 2000
GUIDE_HEAD_CHARS = 1400
GUIDE_TAIL_CHARS = 600
MIN_CONTENT_SCORE = 3
MAX_CHUNKS_PER_POLICY = 3

EXTRA_PROCESS_KEYWORDS: dict[str, tuple[str, ...]] = {
    "转专业申请": ("准入", "转换专业"),
    "勤工助学申请": ("应聘", "登记表"),
    "学生违纪申诉": ("申诉申请书",),
    "奖助学金申请": ("评审程序",),
    "综合测评与评优": ("评审程序",),
}

EXCLUDED_NOTICE_TITLE_MARKERS: dict[str, tuple[str, ...]] = {
    "奖助学金申请": ("通识课程", "课程建设", "教材", "立项"),
}

VERIFIED_CHECKLISTS: dict[str, dict[str, Any]] = {
    "缓考申请": {
        "fields": {
            "steps_mode": "category",
            "steps": [
                "【普通本科生】考试开始前登录教务系统，进入“申请——教学项目报名申请”提交缓考申请并上传相应证明材料；因病来不及准备材料的紧急情况，考前须提前联系所在学院教学办老师向教务处备案，经批准后可后补材料。",
                "【研究生】因特殊原因不能按时应考的，须事先办理缓考申请，经任课教师和学生所在学院同意，并报研究生院批准后方可参加缓考。",
                "【体育课程】于考试周前在教务系统办理缓考手续，经所在学院签署意见、报教务处备案并批准后生效；缓考安排在下学期初进行，最终名单与时间以教务处通知为准。",
            ],
            "materials": (
                "【普通本科生】1.因病（正式规定）：因病住院、急诊留院观察者提供校医院或二级甲等以上医院证明材料；【教务处通知口径】：身体原因提供三甲医院医学诊断证明书（加盖医院专用章并在有效期内），明显踝扭伤等外伤经校医院现场诊断并签名的门诊病历拍照上传；"
                "2.直系亲属重大变故：相关证明及情况说明（由父母其中一人签字、辅导员签署意见并签名、加盖学办章或学院副书记签名）；"
                "3.代表学校参加重要竞赛、会议、交流活动：组织单位证明；"
                "4.考试时间冲突：教务系统考试时间冲突截屏照片；"
                "5.经认可的其他事项：相应情况说明和证明材料。"
            ),
            "location": "【普通本科生及体育课程】教务系统——申请——教学项目报名申请；紧急备案联系所在学院教学办并报教务处。【研究生】任课教师、所在学院及研究生院。",
            "deadline": "【普通本科生】原则上在考试开始前按规定流程办理手续（未申请或未获批准不参加考试按旷考处理）。【研究生】须事先办理缓考申请。【体育课程】可于考试周前在教务系统办理，下学期初缓考具体时间以教务处通知为准。",
            "basis_clauses": (
                "《浙江财经大学本科生课程考核管理办法》（浙财大〔2026〕311号）第二十八条、第三十条；"
                "《浙江财经大学研究生课程教学管理办法》（浙财大〔2026〕223号）第三十条；"
                "《浙江财经大学体育课程管理办法》（浙财大〔2026〕314号）第八条；"
                "《浙江财经大学学生违纪处分规定》（浙财大〔2025〕386号）及《缓考申请注意事项》"
            ),
        },
        "source_doc_ids": [13, 37, 79, 25],
        "source_notice_ids": [2],
    },
    "勤工助学申请": {
        "fields": {
            "steps_mode": "category",
            "steps": [
                "【本科生校内勤工助学】学生本人提出书面申请，填写《浙江财经大学本科生勤工助学岗位应聘登记表》，经所在学院审核后凭登记表参加当学年全校公开招聘；用工部门与学生实行双向选择选聘（一名学生只能应聘一个校内岗位，同时在多个部门勤工助学只核发一个岗位报酬）。",
                "【研究生“三助一辅”】设岗单位于每学期末报送下学期岗位需求，每学期开学初由党委研究生工作部公布岗位数量、职责、工作时间与应聘条件；符合条件的研究生填写应聘材料向设岗单位提出申请，经遴选公示无异议并接受岗前培训后上岗（每人只能同时聘任一个岗位）。",
            ],
            "materials": (
                "【本科生校内勤工助学】书面申请及《浙江财经大学本科生勤工助学岗位应聘登记表》（经所在学院审核）。"
                "【研究生“三助一辅”】按党委研究生工作部公布的岗位要求填写并提交应聘材料。"
            ),
            "location": (
                "【本科生校内勤工助学】向所在学院提交书面申请并审核，学校学生资助管理中心（隶属学生处）负责公布全校岗位并协调组织招聘。"
                "【研究生“三助一辅”】向各设岗单位提出申请，由党委研究生工作部统筹审批与公布。"
            ),
            "deadline": (
                "【本科生校内勤工助学】固定岗位以学年为单位，由用工部门于每学年初申报，学生资助管理中心每学年公布全校岗位并协调组织公开招聘（具体报名与双选时间以学生处及所在学院当学年招聘通知为准）；临时岗位须由用工部门于用工前提前3日申报，原则上持续不超过2周；在校期间每生每周工时不超过10小时、每月不超过40小时，用工部门于用工当月30日前报送当月《学生勤工助学劳动报酬发放表》。"
                "【研究生“三助一辅”】“三助”岗位一学期一聘一考核（每学期末设岗单位报送下学期岗位需求、每学期开学初由党委研究生工作部公布岗位并组织申请聘任）；兼职辅导员一年一聘，第一学期末进行中期考核。"
            ),
            "basis_clauses": (
                "《浙江财经大学本科学生勤工助学管理办法》第一条、第四条、第六条、第七条、第十条、第十一条、第十二条、第十五条、第十六条；"
                "《浙江财经大学学生资助管理办法》（浙财大〔2021〕182号）第八条、第二十一条；"
                "《浙江财经大学研究生“三助一辅”工作管理办法》（浙财大〔2025〕63号）第三条、第九条、第十条、第十一条、第十三条、第十九条"
            ),
        },
        "source_doc_ids": [7, 27, 51],
        "source_notice_ids": [],
    },
    "成绩证明开具": {
        "fields": {
            "steps_mode": "category",
            "steps": [
                "【2008级起（电子证明）】登录本科生电子证明系统（http://report.zufe.edu.cn/student/），或通过教务处网站首页“本科生电子证明系统”及“学在浙财”微信公众号相关栏目进入，使用学号和信息门户密码登录。",
                "登录系统后，先在左上方“邮件管理”栏目设置个人邮箱，再在“服务申请”栏目浏览成绩单等内容，预览后发送至个人邮箱（预览下载无电子章，发送至邮箱带电子章）。",
                "【2008级起（纸质证明）】途径一：电子证明发送至邮箱下载后彩色打印；途径二：在A教学楼一楼西大厅或行政楼一楼自助打印机终端使用校园码或账号密码自助打印（在校本科生免费打印合计5份，超出后每份5元）。如需加盖鲜章，打印后到行政楼114办理。",
                "【2008级以前】在“浙江财经大学”公众号——“微服务”——“远程查档”申请邮寄原始成绩表复印件，或至档案馆复印原始成绩表；有出国等需求可根据原始成绩表自制中英文成绩表交教务处审核盖章。",
            ],
            "materials": "【2008级起】学号与信息门户密码、个人邮箱、校园码（自助打印登录或超出免费份数付费时使用）。【2008级以前】原始成绩表及按服务专区FAQ自制的中英文格式成绩表（如需出国等审核盖章）",
            "location": "电子证明系统（http://report.zufe.edu.cn/student/）或“学在浙财”微信公众号；自助打印机（A教学楼一楼西大厅、行政楼一楼）；加盖鲜章（行政楼114）；2008级以前（“浙江财经大学”公众号微服务“远程查档”、档案馆、教务处）",
            "deadline": "【普通本科生】电子证明系统（http://report.zufe.edu.cn/student/）及A教学楼一楼西大厅、行政楼一楼自助打印机均为常规自助服务，无统一截止日期，学生按需随时登录或自助打印；如需加盖学校鲜章，在打印后于学校正常工作日办公时段前往行政楼114办理；2008级以前学生可通过“浙江财经大学”公众号微服务“远程查档”随时线上申请，或于工作日前往档案馆复印并交教务处审核盖章。",
            "basis_clauses": "《浙江财经大学本科生成绩证明、在读证明等办理途径》（2023-08-07 教务处通知第1–3项，区分2008级起电子/纸质打印与2008级以前查档途径）；《浙江财经大学学分绩点计算方法(含盖章版）》",
        },
        "source_doc_ids": [],
        "source_notice_ids": [3, 88],
    },
    "休学办理": {
        "fields": {
            "steps_mode": "category",
            "steps": [
                "【本科生（2021级起）】由本人提出书面申请（因病须附指定医院证明和校医院意见；创业须附创业相关证明材料并经所在学院及创业学院审核），经所在学院领导审核同意，报教务处批准后发给休学通知（学校认为必须休学者由教务处发给休学通知）；休学学生应在规定期限内办理手续离校。",
                "【研究生】由本人提出申请（因病须附指定二级甲等及以上医院诊断意见；创业须附相关证明材料；定向培养须同时提交所在单位书面意见），经导师和所在学院审核同意，报研究生院批准后生效；休学学生应当及时办理手续并离校。",
            ],
            "materials": (
                "【本科生（2021级起）】本人书面申请；因病休学须提供学校指定医院证明和校医院意见；休学创业须提供创业相关证明材料。"
                "【研究生】本人申请；因病休学须提供学校指定的二级甲等及以上医院诊断意见；因创业休学须提供相关证明材料；定向培养研究生须同时提交所在单位书面意见。"
            ),
            "location": "【本科生】所在学院、教务处（涉及因病意见经校医院；涉及创业另经创业学院审核）。【研究生】导师、所在学院、研究生院。",
            "deadline": (
                "【本科生离校要求】休学学生应在规定期限内办理手续离校（学籍规定第二十八条；退宿手续办理完成之日起5天内搬离寝室，公寓规定第九条）。"
                "【本科生特定申请窗口】仅欠费未按时注册学生从第3周开始至第4周内允许在最长学习年限内申请办理休学（注册规定第四部分第2项），另须并核未请假或未获准两周以上不注册作退学处理条款（学籍规定第五条）。"
                "【研究生离校要求】休学学生应当及时办理手续并离校（研究生学籍规定第二十三条）。"
            ),
            "basis_clauses": (
                "《浙江财经大学本科学生学籍管理规定》（浙财大〔2021〕154号）第五条、第八条、第二十四条、第二十五条、第二十六条、第二十七条、第二十八条、第四十九条；"
                "《浙江财经大学本科生注册管理规定》（浙财大〔2015〕155号）第四部分第2项；"
                "《浙江财经大学研究生学籍管理规定》（浙财大〔2026〕226号）第十一条、第二十二条、第二十三条、第二十四条、第三十七条"
            ),
        },
        "source_doc_ids": [21, 153, 102],
        "source_notice_ids": [84],
    },
    "复学办理": {
        "fields": {
            "steps_mode": "category",
            "steps": [
                "【本科生（2021级起）】休学期满应于学期开学前持有关证件向所在学院申请复学；因病休学须由学校指定医院诊断证明已恢复健康并经校医院复查合格；因其他原因休学须提供必要证明。经所在学院审核同意，报教务处备案、发给复学通知书后方可复学（未经批准复学者不准注册）。",
                "【研究生】休学期满需提前一个月向所在学院申请复学（同时注意在新学期开学两周前未提出复学申请或复查不合格属于第三十条应予退学情形）；因病须持学校指定二级甲等以上医院健康证明，因创业原则上持创业公司完税证明或其他能证明创业的相关材料。经导师和所在学院同意，研究生院批准后复学。",
            ],
            "materials": (
                "【本科生（2021级起）】有关证件；因病休学须学校指定医院恢复健康诊断证明及校医院复查合格证明；因其他原因休学须提供必要的证明。"
                "【研究生】因病休学须学校指定的二级甲等以上医院开具的健康证明；因创业休学原则上须持创业公司的完税证明或其他能证明其创业的相关材料。"
            ),
            "location": "【本科生】所在学院、校医院（因病复查）、教务处备案。【研究生】所在学院、导师、研究生院。",
            "deadline": (
                "【本科生】休学期满，应于学期开学前向所在学院申请复学。"
                "【研究生】休学期满，需提前一个月向所在学院申请复学（第二十七条）；另按第三十条，休学、保留学籍期满在新学期开学两周前未提出复学申请的属于应予退学情形。"
            ),
            "basis_clauses": (
                "《浙江财经大学本科学生学籍管理规定》（浙财大〔2021〕154号）第七条、第二十九条、第三十条、第三十四条、第四十九条；"
                "《浙江财经大学研究生学籍管理规定》（浙财大〔2026〕226号）第二十七条、第二十八条、第三十条、第三十二条"
            ),
        },
        "source_doc_ids": [21, 153],
        "source_notice_ids": [83],
    },
    "奖助学金申请": {
        "fields": {
            "steps_mode": "category",
            "steps": [
                "【一般资助（本科生）】学生根据自身困难情况和对应补助条件及规定，向所在学院提出书面申请；学院负责资助对象资格审定及各类资助名单初审，学生处负责最后审定（国家奖助学金及社会捐资按各自实施细则与当年通知/协议执行）。",
                "【普通本科奖学金】从入学后第二学年开始个人申请，经各学院奖学金评审小组评审、学院党政联席会议审议通过后初评公示（不少于3个工作日），报校本科学生奖学金评审领导小组办公室审核并公示（不少于5个工作日），无异议后公布表彰决定。",
                "【本科出国（境）留学奖助学金】符合条件学生向所在学院提交申请材料，学院初审并内部公示5个工作日后上报校评审组办公室复核，校评审组综合评定并公示5个工作日，无异议后学校发文公布。",
                "【研究生国家／学业奖学金】个人向学院（研究院）评审委员会提出申请，学院初评后在学院内公示不少于5个工作日，无异议后提交学校评审领导小组审定并在全校范围内公示不少于5个工作日。",
                "【研究生励学·学术会议项目】研究生院发布项目申请通知后，由研究生提出申请，培养单位审核材料真实性并组织初审上报，研究生院复核并组织专家组评选、公示。",
            ],
            "materials": (
                "【一般资助（本科生）】书面申请（国家励志奖学金、国家助学金及社会捐资项目按相应细则和当年通知/协议办理）。"
                "【本科出国（境）留学奖助学金】《浙江财经大学本科生出国（境）留学奖助学金申请表》、入学以来所有课程及平均学分绩点成绩单、平均学分绩点专业排名证明材料、护照（通行证）和签证（签注）页复印件、项目结业证书/成绩单或其他能证明本人参加项目的材料。"
                "【研究生国家奖学金】《浙江财经大学研究生国家奖学金申请审批表》。"
                "【研究生学业奖学金】《浙江财经大学研究生学业奖学金申请表》。"
                "【研究生励学·学术会议项目】主办方出具的正式邀请函、口头报告证明、照片、论文录用情况证明及会议手册等证明材料。"
            ),
            "location": (
                "【一般资助（本科生）及本科出国（境）留学奖助学金】向所在学院提出申请。"
                "【普通本科奖学金】向所在学院提出个人申请，经学院评审小组与党政联席会审议后上报校评审领导小组办公室。"
                "【研究生国家／学业奖学金】向所在学院（研究院）评审委员会提出申请。"
                "【研究生励学·学术会议项目】向培养单位提出申请并上报研究生院。"
            ),
            "deadline": (
                "【本科出国（境）留学奖助学金】每年9月30日前提交材料（对应上一年度10月1日至当年度9月30日期间参加的项目）。"
                "【普通本科奖学金】一般每学年第一学期评定前一学年的奖学金，从入学后第二学年开始申请。"
                "【研究生国家奖学金】在规定的期限内提出申请，未按时提交视同放弃。"
                "【研究生学业奖学金】于每年11月中旬之前评定。"
                "【国家奖助与社会捐资／研究生励学项目】以当年学校或研究生院相关通知为准。"
            ),
            "basis_clauses": (
                "《浙江财经大学本科学生奖学金评审办法》（浙财大〔2025〕302号）第二条、第八条、第二十一条、第二十二条、第二十四条、第二十五条；"
                "《浙江财经大学学生资助管理办法》（浙财大〔2021〕182号）第一条、第六条、第二十一条、第二十二条；"
                "《浙江财经大学本科生出国（境）留学奖助学金评审办法》（浙财大〔2022〕58号）第三条、第八条、第十一条、第十三条；"
                "《浙江财经大学研究生国家奖学金评审办法》（浙财大〔2023〕298号）第二条、第十九条、第二十一条；"
                "《浙江财经大学研究生学业奖学金管理办法》（浙财大〔2023〕299号）第二条、第十六条、第十七条；"
                "《浙江财经大学研究生励学奖学金管理办法》（浙财大〔2025〕62号）第十三条、第十五条、第十六条"
            ),
        },
        "source_doc_ids": [2, 27, 163, 62, 63, 49],
        "source_notice_ids": [],
    },
    "转专业申请": {
        "fields": {
            "steps_mode": "category",
            "steps": [
                "【本科生·2025级及以前】先区分大类分流与专业（类）准入；符合第十一条普通准入条件的学生在规定时间内提出申请（每次最多填报两个志愿），准入专业（类）所属学院审核同意后报教务处，教务处汇总报分管校长批准；符合第十二条特殊情形者提出申请并附证明材料，经准入学院及有关部门审核签署意见后由教务处报分管校长批准。",
                "【本科生·2026级】先区分大类分流与专业、项目准入（同专业项目间转换不视作准入但时间和次数参照执行）；按通知时间向目标专业所属学院提出准入申请，录取结果经教务处报分管校长批准后公布生效；未达准入条件但符合第十五条例外情形者，经学院初审、教务处复核后报分管校长审批。",
                "【研究生】因专业调整、导师变动或其他特殊情况必须转专业者，由本人申请，经转出、转入专业双方导师及所在学院同意，报研究生院审核、分管校领导审批。",
            ],
            "materials": (
                "【本科生·2025级特殊申请（第十二条）】提出申请并附相关证明材料；其中入学后发现疾病或生理缺陷者，须附学校指定医疗单位检查证明。"
                "【本科生·2026级例外申请（第十五条第3项）】入学后发现疾病或生理缺陷者，须附学校指定医疗单位检查证明。"
                "【常规准入及研究生分支】现行办法未统一列明学生通用申请表或成绩单清单，具体按学院当期实施方案及通知要求办理。"
            ),
            "location": (
                "【实施单位／办理渠道】2026级大类分流及专业、项目准入准出由各学院负责具体实施，操作流程见各学院实施方案；"
                "2025级及以前由准入专业（类）所属学院负责审核并具体实施（特殊申请经学院及有关部门审核），教务处汇总报批；"
                "研究生经转出、转入双方导师及所在学院同意后报研究生院审核。"
            ),
            "deadline": (
                "【本科生·2026级】在第二、第三学期按学校通知时间提出准入申请，在第三、第四学期进入新专业学习。"
                "【本科生·2025级及以前】在第二至四学期，原则上安排在开学左右，在规定时间内提出申请。"
                "【研究生】现行办法未列明统一申请截止日期。"
            ),
            "basis_clauses": (
                "《浙江财经大学本科学生学籍管理规定》（浙财大〔2021〕154号）第二十一条、第四十九条；"
                "《浙江财经大学本科生大类分流及专业准入准出实施办法》（浙财大〔2025〕347号）第七条、第八条、第十至十四条、第二十条、第二十二条及《2025级本科生大类培养分流及专业（类）准入实施方案》（浙财大〔2025〕315号）对应表行；"
                "《浙江财经大学2026级本科生大类分流及准入准出实施办法》（浙财大〔2026〕218号）第四条、第十一至十八条、第二十四条、第二十六条、第二十七条及《2026级本科生大类分流与准入实施方案》（浙财大〔2026〕342号）对应表行；"
                "《浙江财经大学研究生学籍管理规定》（浙财大〔2026〕226号）第十八条、第十九条"
            ),
        },
        "source_doc_ids": [153, 17, 15, 21],
        "source_notice_ids": [77, 78, 79, 80, 97, 98],
    },
    "综合测评与评优": {
        "fields": {
            "steps_mode": "category",
            "steps": [
                "【本科生·综合测评】班级综合测评工作小组计算德育、智育、体育、美育、劳育等分项成绩与总成绩并排定名次，学院予以公示；有异议自公示起5日内书面向所在学院提出，学院在收到书面意见起3个工作日内答复；公示无异议后报学生处审核备案。",
                "【本科生·荣誉称号】从入学后第二学年开始个人申请（校级优秀毕业生于毕业学年第一学期评选），经学院评审小组初评、学院党政联席会议审议并公示不少于3个工作日（有异议在公示期内书面反馈，3个工作日内答复），报校领导小组办公室审核并公示不少于5个工作日，无异议后公布表彰决定。",
                "【研究生·综合素质测评】每年按规定学年周期由本人提供各项成果证明材料，学院（研究院）审定结果后在院内公示3个工作日（有异议向本单位测评工作领导小组提出申诉），无异议后报党委研究生工作部备案。",
                "【研究生·荣誉称号】本人如实提交申请材料向学院（研究院）评审委员会申请，经初评并在院内公示不少于3个工作日，无异议后提交学校审定并在全校范围内公示不少于3个工作日。",
            ],
            "materials": (
                "【本科生】综合测评与荣誉称号初申未见统一附件表；仅加分项须提交对应佐证：各级荣誉奖励须有正式表彰文件和荣誉奖励证书，作品加分须有刊物或录用证明。"
                "【研究生】综合素质测评由本人提供各项成果证明材料；参评创新成果署名单位须为浙江财经大学，并提供刊物或证书原件（学术论文以期刊原件为准，用稿通知不予采信；专利以证书、竞赛以获奖证书、科研项目以原始申报书、著作以正式出版版权页署名等为准）。"
            ),
            "location": (
                "【本科生】综合测评由所在学院组织、班级工作小组计算，异议书面向所在学院提出；荣誉称号初评异议向所在学院评审小组书面提出，学校端由本科学生荣誉称号评审领导小组办公室审核。"
                "【研究生】综合素质测评具体方式由各学院（研究院）实施细则确定，异议向本单位测评工作领导小组提出；荣誉称号向所在学院（研究院）评审委员会申请。"
            ),
            "deadline": (
                "【本科生·综合测评】在每学年9月份组织开展；对测评结果有异议须自公示之日起5日内书面提出。"
                "【本科生·荣誉称号】一般每学年第一学期评定前一学年荣誉称号（十佳青年每两年一次，校级优秀毕业生于毕业学年第一学期进行）；学院及校级公示异议均在公示期内提出。"
                "【研究生】综合素质测评成果取得时间为测评学年秋季学期9月1日至次年8月31日，院内公示3个工作日；荣誉称号未按时提交申请视同放弃。"
            ),
            "basis_clauses": (
                "《浙江财经大学本科学生综合测评办法》（浙财大〔2022〕177号）第二条、第六条、第七条、第十一条、第二十三条；"
                "《浙江财经大学本科学生荣誉称号评审办法》（浙财大〔2025〕301号）第二条、第二十二条、第二十四条、第二十五条；"
                "《浙江财经大学研究生综合素质测评办法》（浙财大〔2023〕297号）第二条、第七条、第八条、第九条、第十九条；"
                "《浙江财经大学研究生荣誉称号评定办法》（浙财大〔2025〕274号）第二条、第十五条"
            ),
        },
        "source_doc_ids": [26, 1, 64, 22],
        "source_notice_ids": [],
    },
    "学生违纪申诉": {
        "fields": {
            "steps_mode": "ordered",
            "steps": [
                "违纪学生在接到学校处分决定（决定书）之日起10日内，向学生申诉处理委员会提出书面申诉（逾期不予受理）；申诉期间原处理或处分决定不停止执行。",
                "申委会（办公室设在校长办公室）在接到申诉书之日起5日内处理：予以受理并告知申诉人，或因材料不齐备限期补正（过期不补正视为不再申诉）。",
                "对予以受理的违纪申诉，申委会在接到申诉申请书后5日内启动处理程序、15日内作出复查结论并告知；需改变原处分决定的，提交学校重新研究决定。",
            ],
            "materials": (
                "1.书面申诉申请书（应当载明：申诉人姓名、班级、学号及其它基本情况；申诉的事项、理由及要求；提出申诉的日期）；"
                "2.附上学校作出的处理或处分决定。"
            ),
            "location": "学生申诉处理委员会（申委会办公室设在校长办公室，负责申诉案件受理等日常工作）",
            "deadline": "自接到学校处理或处分决定（决定书）之日起10日内提出书面申诉（逾期不予受理）；材料不齐备须按申委会要求限期补正；申委会5日内处理受理/补正，15日内作出违纪复查答复。",
            "basis_clauses": (
                "《浙江财经大学学生违纪处分规定》（浙财大〔2025〕386号）第二条、第四十五条、第四十六条、第五十二条；"
                "《浙江财经大学学生申诉管理办法》（浙财大〔2017〕157号）第二条、第六条、第八条、第十条至第十四条、第二十条、第三十三条"
            ),
        },
        "source_doc_ids": [25, 10],
        "source_notice_ids": [],
    },
    "补考与重修办理": {
        "fields": {
            "steps_mode": "category",
            "steps": [
                "【本科生·普通补考】期末考核不及格且无旷考、违纪、被取消考试资格、重修、缓考情形者，新学期开学前主动在教务系统查询缓补考课程名单、时间与地点并按时参加（每门课程仅有一次补考机会；自愿放弃可在名单公布期间申请）。",
                "【本科生·课程重修】必修课补考仍不及格或选修课不及格需要重修的，在学校规定时间内通过教务系统网上选课（“报名申请——重修选课”）并随现有课程班跟班听课（人数多时可申请加开教学班）；与教学环节时间冲突可向任课教师书面申请免听；结业生在最长学习年限内可按规定申请返校重修。",
                "【本科生·体育课程】体育课不及格可在下学期初补考一次；补考不及格或无成绩者在下一对应学期第三轮选课期间网上选课重修（体育课程不得申请免听或免修）。",
                "【研究生·补考与重修】课程成绩不合格可参加一次补考（公共课由研究生院会同开课学院安排，专业课由开课学院自行安排）；必修课不合格且未通过补考者，在开学两周内提出随下一届重修申请，经导师和所在学院同意、研究生院批准后方可重修。",
            ],
            "materials": (
                "【本科生·普通补考】无需提交书面申请材料，新学期开学前通过教务系统查询缓补考名单、时间与地点，凭学生证（或准考证）等有效证件按时参加考试。"
                "【本科生·常规重修及体育课程重修】常规跟班重修直接通过教务系统网上选课（【报名申请】--【重修选课】），无需提交纸质材料；"
                "若重修课程与必修课程时间冲突需申请免听（体育课程不得免听），须填写《浙江财经大学课程免听申请表》（一式两份）并附相应课表，经任课教师签字同意及所在学院审核审批；"
                "结业生返校重修按规定提出书面申请。"
                "【研究生】普通补考无需另行提交书面申请，按研究生院或开课学院安排参加；必修课补考未通过申请随下一届重修的，须在开学两周内提交书面重修申请并经导师、所在学院同意及研究生院批准。"
            ),
            "location": (
                "【本科生】教务系统（http://jwc.zufe.edu.cn/ ，重修选课路径：【报名申请】--【重修选课】）；教务处负责全校性课程缓补考组织与公布，开课学院负责重修考核及过程管理；冲突免听书面申请向任课教师提出。"
                "【研究生】开课学院、导师及研究生院。"
            ),
            "deadline": (
                "【本科生·普通补考】新学期开学前在教务系统公布名单、时间、地点，一般在新学期教学第一周内集中进行；自愿放弃补考仅可在缓补考名单公布期间申请。"
                "【本科生·一般重修】按学校规定时间网上选课；结业生不合格课程可在结业后至最长学习年限内、于课程开课学期开学后两周内申请返校重修。"
                "【本科生·体育课程】补考名单与时间以教务处通知为准，重修在下一对应学期第三轮选课期间网上选择。"
                "【研究生】补考一般在下一学期开学初进行；必修课重修须在开学两周内提出申请。"
            ),
            "basis_clauses": (
                "《浙江财经大学本科生课程考核管理办法》（浙财大〔2026〕311号）第十二条、第十五条、第二十九条、第三十条；"
                "《浙江财经大学本科生课程重修管理办法》（浙财大〔2021〕156号）第二条、第四条；"
                "《浙江财经大学本科学生学籍管理规定》（浙财大〔2021〕154号）第十四条、第四十三条；"
                "《浙江财经大学体育课程管理办法》（浙财大〔2026〕314号）第九条；"
                "《浙江财经大学本科生选课办法（试行）》（浙财大〔2021〕155号）第二十二条；"
                "《浙江财经大学本科生课程免听规定》；《浙江财经大学考场规则》（浙财大〔2014〕137号）；"
                "《浙江财经大学研究生课程教学管理办法》（浙财大〔2026〕223号）第三十一条、第三十二条、第三十八条"
            ),
        },
        "source_doc_ids": [13, 90, 153, 79, 91, 37, 173, 179],
        "source_notice_ids": [11, 52],
    },
    "毕业与学位资格审核": {
        "fields": {
            "steps_mode": "ordered",
            "steps": [
                "【第六学期第一轮选课前】学生对照本专业培养方案自查学业修读情况。",
                "【第七学期第一轮选课前】学院完成毕业资格初审，学生及时查询并确认初审结果。",
                "【第八学期】学院完成毕业资格终审：符合毕业要求者进入学士学位申请与授予审核环节；不符合者办理结业确认或申请延长学制（延长学制可在教务系统“报名申请——学籍异动申请——延长学制”路径填报并上传申请表）。",
                "【第八学期学位申请】学生在规定时间内根据通知完成学士学位申请；若无按条件或暂缓授予情形，或符合《浙江财经大学学位授予工作细则》第六条第（一）款按条件授予要求，进入正常授予审核流程；否则进入延期授予流程。",
                "【正常授予审核流程】学院对授予学士学位资格进行审查、报学院学位评定分委员会投票表决与公示，并将名单及有关材料报教务处；教务处复核后提交校学位评定委员会审查并公示；审定通过后领取毕业证书、学士学位证书。",
                "【延期授予流程】先行领取毕业证书，暂缓一年授予学士学位证书；学生在毕业九个月后至最长学习年限加1年期满前两个月内（流程图标注次年4—6月份申请），向所在学院递交《浙江财经大学学士学位申请表》，经学院初审签署意见、学院学位评定分委员会审批公示及教务处复核后报校学位评定委员会审定公示，通过后领取学士学位证书。",
            ],
            "materials": "【常规毕业与学位申请】按当期学校通知要求提交学士学位申请。【按条件授予、暂缓授予或结业换发毕业证后申请（第六条、第七条）】须至教务处“服务专区—学生专区”下载并填写《浙江财经大学学士学位申请表》，按条件授予申请人同时附相应证明材料（A类科技竞赛获奖证书、符合要求的论文、前七学期GPA证明或研究生录取通知书及相关成绩单/语言证明等）。【延长学制（如未达毕业要求）】填报《浙江财经大学学生延长学制申请表》并经本人与家长签字。",
            "location": "【办理单位／渠道】所在学院（毕业资格初审、终审，材料受理与学院学位评定分委员会审查公示）；教务处（资格复核并提交校学位评定委员会）；教务系统（学生自查学业修读、查询确认结果及延长学制填报）；教务处官网“服务专区—学生专区”（下载《浙江财经大学学士学位申请表》）。",
            "deadline": "毕业资格自查：第六学期第一轮选课前；学院初审及学生确认：第七学期第一轮选课前；毕业资格终审及学位申请：第八学期按学校通知执行；按条件授予相关论文/成果截止：毕业当年6月底；暂缓授予延期申请：毕业九个月后至最长学习年限加1年期满前两个月内（流程图标注次年4—6月份申请，在毕业一年后至最长学习年限加1年内授予）。",
            "basis_clauses": "《浙江财经大学学位授予工作细则》（浙财大〔2025〕106号）第四条、第五条、第六条、第七条、第十条；《浙江财经大学本科学生学籍管理规定》（浙财大〔2021〕154号）第三十九条、第四十条、第四十一条、第四十二条、第四十三条、第四十六条；《浙江财经大学本科生毕业及授予学士学位资格审核流程》（2026-12-07）及《浙江财经大学学士学位申请表》（2025-11-25）。",
        },
        "source_doc_ids": [168, 153],
        "source_notice_ids": [81, 86],
    },
}

SYSTEM_PROMPT = """你是浙江财经大学办事流程信息抽取器。必须严格遵守以下规则：
1. 只能使用用户提供的“原文证据”，不得使用外部知识、常识或推测补全。
2. 任何未在原文证据中明确出现的信息，必须严格输出“未在公开材料中找到”，不得改写、扩写或编造。
3. steps 必须是字符串数组；若原文没有明确步骤，输出 ["未在公开材料中找到"]。
4. materials、location、deadline、basis_clauses 均为字符串；缺失时输出“未在公开材料中找到”。
5. 只输出一个 JSON 对象，不要输出 Markdown、解释或任何额外文字。
JSON 格式：{"steps": ["..."], "materials": "...", "location": "...", "deadline": "...", "basis_clauses": "..."}"""


@dataclass(slots=True)
class EvidenceItem:
    kind: Literal["policy", "notice"]
    record_id: int
    title: str
    content: str
    score: int
    notice_type: str | None = None
    clause_number: str | None = None
    doc_number: str | None = None
    source_url: str | None = None


def _keywords_for(process_name: str) -> tuple[str, ...]:
    keywords = list(PROCESS_KEYWORDS.get(process_name, ()))
    keywords.extend(EXTRA_PROCESS_KEYWORDS.get(process_name, ()))
    if process_name not in keywords:
        keywords.insert(0, process_name)
    for suffix in ("申请", "办理"):
        if process_name.endswith(suffix) and len(process_name) > len(suffix) + 1:
            stem = process_name[: -len(suffix)]
            if stem not in keywords:
                keywords.append(stem)
    return tuple(dict.fromkeys(keywords))


def _score_evidence(
    keywords: tuple[str, ...],
    title: str,
    content: str,
) -> tuple[int, int]:
    """返回标题得分与正文得分；正文每个核心词最多累计 3 次。"""

    title_score = sum(5 for keyword in keywords if keyword in title)
    content_score = sum(min(content.count(keyword), 3) for keyword in keywords)
    return title_score, content_score


def _passes_relevance(title_score: int, content_score: int) -> bool:
    """标题命中核心词，或正文达到最低命中次数，才允许作为证据。"""

    return title_score > 0 or content_score >= MIN_CONTENT_SCORE


def _is_excluded_notice(process_name: str | None, notice_title: str) -> bool:
    if not process_name:
        return False
    markers = EXCLUDED_NOTICE_TITLE_MARKERS.get(process_name, ())
    return any(marker in notice_title for marker in markers)


def _collect_notice_evidence(
    notices: list[NoticeSnapshot],
    keywords: tuple[str, ...],
    *,
    process_name: str | None = None,
) -> list[EvidenceItem]:
    items: list[EvidenceItem] = []
    for notice in notices:
        if _is_excluded_notice(process_name, notice.title):
            continue
        content = (notice.content or "").strip() or notice.title
        title_score, content_score = _score_evidence(keywords, notice.title, content)
        if not _passes_relevance(title_score, content_score):
            continue
        score = title_score + content_score
        if notice.notice_type == "guide":
            score += 4
        elif notice.notice_type == "notice":
            score += 1
        items.append(
            EvidenceItem(
                kind="notice",
                record_id=notice.id,
                title=notice.title,
                content=content,
                score=score,
                notice_type=notice.notice_type,
                source_url=notice.source_url,
            )
        )
    order = {"guide": 0, "notice": 1, "calendar": 2}
    items.sort(
        key=lambda item: (
            -item.score,
            order.get(item.notice_type or "", 3),
            item.record_id,
        )
    )
    return items


def _collect_policy_evidence(
    rows: list[Any],
    keywords: tuple[str, ...],
) -> list[EvidenceItem]:
    items: list[EvidenceItem] = []
    for chunk, document in rows:
        content = "\n".join(
            part
            for part in (chunk.section_title or "", chunk.content or "")
            if part
        )
        title_score, content_score = _score_evidence(keywords, document.title, content)
        if not _passes_relevance(title_score, content_score):
            continue
        score = title_score + content_score
        items.append(
            EvidenceItem(
                kind="policy",
                record_id=document.id,
                title=document.title,
                content=content,
                score=score,
                clause_number=chunk.clause_number,
                doc_number=document.doc_number,
                source_url=document.source_url,
            )
        )
    items.sort(key=lambda item: (-item.score, item.record_id, item.clause_number or ""))
    return items


def _select_evidence(
    notice_items: list[EvidenceItem],
    policy_items: list[EvidenceItem],
    limit: int = MAX_EVIDENCE,
) -> list[EvidenceItem]:
    """指南保留一半配额，其余优先政策依据，避免只抽到通知而缺少条款。"""

    selected: list[EvidenceItem] = []
    selected_keys: set[tuple[str, int, str | None]] = set()
    policy_counts: dict[int, int] = {}

    def take(pool: list[EvidenceItem]) -> None:
        for item in pool:
            if len(selected) >= limit:
                return
            key = (item.kind, item.record_id, item.clause_number)
            if key in selected_keys:
                continue
            if item.kind == "policy" and policy_counts.get(item.record_id, 0) >= (
                MAX_CHUNKS_PER_POLICY
            ):
                continue
            selected.append(item)
            selected_keys.add(key)
            if item.kind == "policy":
                policy_counts[item.record_id] = policy_counts.get(item.record_id, 0) + 1

    take(notice_items[: limit // 2])
    take(policy_items)
    take(notice_items)
    selected.sort(key=lambda item: (-item.score, item.kind, item.record_id))
    return selected


def _is_placeholder_checklist(checklist: ProcessChecklist) -> bool:
    """仅把占位/空清单视为可自动刷新，避免覆写人工维护内容。"""

    return normalize_checklist_fields(checklist.steps_json) == missing_checklist_template()


def _truncate_evidence_content(content: str, notice_type: str | None) -> str:
    """指南超长时保留头尾，确保文末办理地点与截止时间不被截断。"""

    if len(content) <= MAX_EVIDENCE_CHARS:
        return content
    if notice_type == "guide":
        return (
            f"{content[:GUIDE_HEAD_CHARS]}\n"
            "……（中间内容省略，保留开头与文末办理信息）……\n"
            f"{content[-GUIDE_TAIL_CHARS:]}"
        )
    return content[:MAX_EVIDENCE_CHARS]


def _format_evidence(evidence: list[EvidenceItem]) -> str:
    lines: list[str] = []
    for index, item in enumerate(evidence, start=1):
        if item.kind == "notice":
            type_label = f"通知快照（{item.notice_type or 'notice'}）"
            meta = item.source_url or ""
        else:
            type_label = "正式政策"
            meta_parts = [part for part in (item.doc_number, item.clause_number) if part]
            meta = "｜".join(meta_parts) or (item.source_url or "")
        lines.append(
            f"[{index}] 类型：{type_label}｜标题：{item.title}\n"
            f"来源：{meta or '未标注'}\n"
            f"原文：{_truncate_evidence_content(item.content, item.notice_type)}"
        )
    return "\n\n".join(lines)


def _parse_json_object(content: str) -> dict[str, Any]:
    text = content.strip()
    if text.startswith("```"):
        text = text.strip("`")
        if text.lower().startswith("json"):
            text = text[4:].strip()
    try:
        payload = json.loads(text)
    except json.JSONDecodeError:
        start = text.find("{")
        if start < 0:
            raise ValueError("DeepSeek 未返回合法 JSON 对象") from None
        try:
            # raw_decode 只消费首个完整 JSON 对象，可忽略尾随解释文字。
            payload, _end = json.JSONDecoder().raw_decode(text[start:])
        except json.JSONDecodeError:
            raise ValueError("DeepSeek 未返回合法 JSON 对象") from None
    if not isinstance(payload, dict):
        raise ValueError("DeepSeek 返回的 JSON 不是对象")
    return payload


async def _extract_fields(
    client: DeepSeekClient,
    process_name: str,
    evidence: list[EvidenceItem],
) -> dict[str, Any]:
    if not evidence:
        logger.info("流程「%s」未匹配到原文证据，保持占位", process_name)
        return normalize_checklist_fields({})

    messages = [
        {"role": "system", "content": SYSTEM_PROMPT},
        {
            "role": "user",
            "content": (
                f"办事事项：{process_name}\n\n"
                f"原文证据（共 {len(evidence)} 条）：\n{_format_evidence(evidence)}"
            ),
        },
    ]
    result = await client.chat(
        messages,
        temperature=0,
        max_tokens=1200,
        response_format={"type": "json_object"},
    )
    payload = _parse_json_object(result.content)
    return normalize_checklist_fields(
        {key: payload.get(key) for key in CHECKLIST_KEYS}
    )


def _unique_ids(items: list[EvidenceItem], kind: str) -> list[int]:
    return list(
        dict.fromkeys(item.record_id for item in items if item.kind == kind)
    )


def _print_dry_run(
    checklist: ProcessChecklist,
    fields: dict[str, Any],
    evidence: list[EvidenceItem],
) -> None:
    print(
        json.dumps(
            {
                "process_name": checklist.process_name,
                "category": checklist.category,
                "fields": fields,
                "source_doc_ids": _unique_ids(evidence, "policy"),
                "source_notice_ids": _unique_ids(evidence, "notice"),
                "evidence": [
                    {
                        "kind": item.kind,
                        "id": item.record_id,
                        "title": item.title,
                        "score": item.score,
                    }
                    for item in evidence
                ],
            },
            ensure_ascii=False,
            indent=2,
        )
    )


async def _apply_verified_checklists(
    session: Any,
    processes: list[ProcessChecklist],
    *,
    dry_run: bool,
) -> int:
    valid_doc_ids = set(
        await session.scalars(
            select(PolicyDocument.id).where(PolicyDocument.status == "effective")
        )
    )
    valid_notice_ids = set(
        await session.scalars(select(NoticeSnapshot.id))
    )
    updated = 0
    skipped = 0
    for checklist in processes:
        spec = VERIFIED_CHECKLISTS.get(checklist.process_name)
        if spec is None:
            skipped += 1
            logger.warning("流程「%s」未配置权威核验条目，跳过", checklist.process_name)
            continue
        fields = normalize_checklist_fields(spec["fields"])
        doc_ids = [
            doc_id for doc_id in spec.get("source_doc_ids", []) if doc_id in valid_doc_ids
        ]
        notice_ids = [
            notice_id
            for notice_id in spec.get("source_notice_ids", [])
            if notice_id in valid_notice_ids
        ]
        if dry_run:
            print(
                json.dumps(
                    {
                        "process_name": checklist.process_name,
                        "category": checklist.category,
                        "fields": fields,
                        "source_doc_ids": doc_ids,
                        "source_notice_ids": notice_ids,
                    },
                    ensure_ascii=False,
                    indent=2,
                )
            )
            updated += 1
            continue

        changed = (
            normalize_checklist_fields(checklist.steps_json) != fields
            or list(checklist.source_doc_ids or []) != doc_ids
            or list(checklist.source_notice_ids or []) != notice_ids
        )
        if not changed:
            skipped += 1
            continue
        checklist.steps_json = fields
        checklist.source_doc_ids = doc_ids
        checklist.source_notice_ids = notice_ids
        updated += 1

    if not dry_run and updated:
        await session.commit()

    mode_label = "dry-run（未写库）" if dry_run else "已同步数据库"
    print(
        f"权威核验清单同步完成：共 {len(processes)} 项，更新 {updated} 项，"
        f"跳过 {skipped} 项，{mode_label}"
    )
    return 0


async def _run(
    *,
    only: str | None,
    dry_run: bool,
    overwrite: bool = False,
    apply_verified: bool = False,
) -> int:
    async with AsyncSessionLocal() as session:
        processes = list(
            await session.scalars(
                select(ProcessChecklist).order_by(ProcessChecklist.id)
            )
        )
        if only:
            processes = [
                process
                for process in processes
                if process.process_name == only or only in process.process_name
            ]
            if not processes:
                print(f"未找到匹配的办事流程：{only}", file=sys.stderr)
                return 1
        if not processes:
            print("数据库中没有办事流程清单，请先执行 ingest_corpus.py", file=sys.stderr)
            return 1

        if apply_verified:
            return await _apply_verified_checklists(
                session,
                processes,
                dry_run=dry_run,
            )

        notices = list(
            await session.scalars(
                select(NoticeSnapshot)
                .where(NoticeSnapshot.is_expired.is_(False))
                .order_by(NoticeSnapshot.id.desc())
            )
        )
        policy_rows = list(
            (
                await session.execute(
                    select(PolicyChunk, PolicyDocument)
                    .join(
                        PolicyDocument,
                        PolicyChunk.document_id == PolicyDocument.id,
                    )
                    .where(PolicyDocument.status == "effective")
                    .order_by(PolicyDocument.id, PolicyChunk.chunk_index)
                )
            ).all()
        )

        client = DeepSeekClient()
        failures = 0
        try:
            if not client.is_configured:
                print(
                    "DeepSeek 未配置 API Key，无法执行证据抽取。",
                    file=sys.stderr,
                )
                return 1

            skipped = 0
            for checklist in processes:
                if not overwrite and not _is_placeholder_checklist(checklist):
                    skipped += 1
                    logger.info(
                        "流程「%s」已有内容，默认跳过；如需覆写请加 --overwrite",
                        checklist.process_name,
                    )
                    continue
                keywords = _keywords_for(checklist.process_name)
                notice_items = _collect_notice_evidence(
                    notices,
                    keywords,
                    process_name=checklist.process_name,
                )
                policy_items = _collect_policy_evidence(policy_rows, keywords)
                evidence = _select_evidence(notice_items, policy_items)
                try:
                    fields = await _extract_fields(
                        client,
                        checklist.process_name,
                        evidence,
                    )
                except Exception as exc:
                    logger.exception("流程「%s」抽取失败：%s", checklist.process_name, exc)
                    failures += 1
                    continue

                if dry_run:
                    _print_dry_run(checklist, fields, evidence)
                    continue

                checklist.steps_json = fields
                checklist.source_doc_ids = _unique_ids(evidence, "policy")
                checklist.source_notice_ids = _unique_ids(evidence, "notice")
                await session.commit()
                logger.info(
                    "流程「%s」已更新：证据 %s 条，政策 %s 份，通知 %s 条",
                    checklist.process_name,
                    len(evidence),
                    len(checklist.source_doc_ids),
                    len(checklist.source_notice_ids),
                )
        finally:
            await client.aclose()

    mode_label = "dry-run（未写库）" if dry_run else "已写回数据库"
    print(
        f"流程清单抽取完成：处理 {len(processes)} 项，跳过 {skipped} 项，"
        f"失败 {failures} 项，{mode_label}"
    )
    return 1 if failures else 0


def main() -> None:
    parser = argparse.ArgumentParser(
        description="基于原文证据抽取办事流程清单（严格占位，禁止编造）"
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="只打印抽取结果，不写回数据库",
    )
    parser.add_argument(
        "--only",
        type=str,
        default=None,
        help="仅处理指定流程名称（支持名称子串匹配）",
    )
    parser.add_argument(
        "--overwrite",
        action="store_true",
        help="强制覆写已含人工维护内容的清单（默认仅更新占位/空清单）",
    )
    parser.add_argument(
        "--apply-verified",
        action="store_true",
        help="将审计核验后的权威清单数据幂等同步到数据库（不调用大模型）",
    )
    args = parser.parse_args()
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s %(message)s",
    )
    raise SystemExit(
        asyncio.run(
            _run(
                only=args.only,
                dry_run=args.dry_run,
                overwrite=args.overwrite,
                apply_verified=args.apply_verified,
            )
        )
    )


if __name__ == "__main__":
    main()
