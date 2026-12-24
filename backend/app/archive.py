from fastapi import HTTPException

LEGACY_COLUMNS = ('总', '读书时间', '新闻纵天下', '天下体育', '男生女生', '英语沙龙',
                  '音乐咖啡屋', '人物访谈', '心理导航', '生活时尚', '神游天下')
CURRENT_COLUMNS = ('总', '新闻纵览', '读书时间', '榜样力量', '中华文脉', '当代青年')
COLUMN_COHORT = 2026
ARCHIVE_YEARS = tuple(range(2026, 1998, -1))


def columns_for(year):
    return CURRENT_COLUMNS if year >= COLUMN_COHORT else LEGACY_COLUMNS


def check_archive(year, column, *, historical=False):
    if year not in ARCHIVE_YEARS:
        raise HTTPException(422, '无效的入学年级')
    columns = set(columns_for(year))
    if historical:
        columns.update(LEGACY_COLUMNS)
    if column not in columns:
        raise HTTPException(422, '栏目不属于该年级')


def column_config():
    return {'from_year': COLUMN_COHORT, 'legacy': LEGACY_COLUMNS, 'current': CURRENT_COLUMNS}
