from datetime import date, datetime, time, timedelta
from werkzeug.security import generate_password_hash
from app import app, db, init_db

with app.app_context():
    init_db()
    conn=db()
    email='demo@lifesync.test'
    row=conn.execute('SELECT id FROM users WHERE email=?',(email,)).fetchone()
    if row:
        uid=row['id']
        conn.execute('DELETE FROM users WHERE id=?',(uid,))
    cur=conn.execute("INSERT INTO users(name,email,password_hash,course,semester,reminder_lead_minutes,created_at,welcomed_at) VALUES(?,?,?,?,?,?,?,?)",('Jeevasri B.',email,generate_password_hash('LifeSync2026'),'B.Tech Computer Science','Semester 5',120,(datetime.now()-timedelta(days=45)).isoformat(timespec='seconds'),(datetime.now()-timedelta(days=45)).isoformat(timespec='seconds')))
    uid=cur.lastrowid
    now=datetime.now()
    samples=[
        ('Computer Networks Packet Analysis','Wireshark TCP trace','CS304','Assignment','High',now-timedelta(hours=6),'Pending'),
        ('DBMS Normalization Lab','Upload ER diagram and 3NF SQL scripts.','CS302','Assignment','High',now+timedelta(hours=14),'In Progress'),
        ('Operating Systems Midterm','Hall 2B','CS301','Exam','High',now+timedelta(days=3,hours=8),'In Progress'),
        ('AI Mini-Project Proposal','Abstract and dataset','AI205','Project','Medium',now+timedelta(days=11),'Pending'),
        ('Semester 5 Library Book Return','Central Library','','Other','Low',now-timedelta(days=1),'Completed')]
    for title,desc,code,cat,pri,due,status in samples:
        cur=conn.execute('INSERT INTO deadlines(user_id,title,description,course_code,category,priority,due_at,status,completed_at) VALUES(?,?,?,?,?,?,?,?,?)',(uid,title,desc,code,cat,pri,due.isoformat(timespec='minutes'),status,(now-timedelta(days=1)).isoformat(timespec='seconds') if status=='Completed' else None))
        if status!='Completed': conn.execute('INSERT INTO reminders(user_id,deadline_id,title,remind_at,is_read) VALUES(?,?,?,?,0)',(uid,cur.lastrowid,title+' reminder',(due-timedelta(hours=2)).isoformat(timespec='minutes')))
    today=date.today().isoformat()
    plans=[('Morning DSA Warmup (Graphs)','Solved two BFS/DFS problems.','08:00','09:00','Academic',1),('DBMS Lab & ER Schema Review','Finalize 3NF normalization tables.','10:00','11:30','Academic',0),('Lunch & Library Printouts','Print lab record sheets.','13:00','14:00','Personal',0),('Campus Track Run (4 km)','Evening cardio session.','17:30','18:15','Health',0)]
    for title,desc,start,end,category,done in plans: conn.execute('INSERT INTO activities(user_id,title,description,date,start_time,end_time,category,is_done) VALUES(?,?,?,?,?,?,?,?)',(uid,title,desc,today,start,end,category,done))
    goals=[('Flask + SQLite Mini-Project','Academic',date.today()+timedelta(days=18),['Design SQLite schema & auth routes','Build Deadline Radar urgency logic','Connect progress charts','Prepare demo']),('5K Campus Run Training','Personal',date.today()+timedelta(days=35),['Run 2 km without stopping','Complete 3 morning runs weekly','Reach 4 km pace','Complete 5K loop'])]
    for title,typ,target,milestones in goals:
        cur=conn.execute('INSERT INTO goals(user_id,title,type,target_date) VALUES(?,?,?,?)',(uid,title,typ,target.isoformat()))
        for i,m in enumerate(milestones): conn.execute('INSERT INTO milestones(goal_id,title,is_done) VALUES(?,?,?)',(cur.lastrowid,m,1 if i<2 else 0))
    conn.execute("INSERT INTO coin_transactions(user_id,amount,reason,earned_date,created_at) VALUES(?,30,'Demo starter balance',?,?)",(uid,today,now.isoformat(timespec='seconds')))
    if not conn.execute('SELECT 1 FROM store_items LIMIT 1').fetchone():
        catalog={
            'Snacks':[('Cookie break',5,'A virtual cookie and a tiny pause.'),('Bubble tea treat',10,'A cheerful drink for your study break.'),('Fruit bowl',8,'A fresh little pick-me-up.'),('Choco brownie',12,'Rich, cozy and completely virtual.'),('Fancy latte',18,'A warm cup for a focused hour.'),('Snack box',25,'A mix of study-time favorites.')],
            'Books':[('Pocket poetry',8,'A few lovely lines for later.'),('Creative journal',12,'A fresh page for your thoughts.'),('Mystery novella',15,'A cozy story for your next break.'),('Study skills guide',20,'Gentle ideas for focused learning.'),('Fantasy adventure',25,'A new world to get lost in.'),('Bookshop bundle',30,'A virtual stack of delightful reads.')],
            'Toys':[('Tiny plant buddy',5,'A low-maintenance virtual friend.'),('Desk duck',8,'Your tiny desk cheerleader.'),('Cloud plush',12,'Soft vibes for a busy week.'),('Pixel pet',18,'A little digital companion.'),('Pocket puzzle',22,'A brain break in miniature.'),('Star plushie',30,'A soft star who believes in you.')]
        }
        for category,items in catalog.items():
            for name,price,description in items: conn.execute('INSERT INTO store_items(name,category,price_coins,image,description) VALUES(?,?,?,?,?)',(name,category,price,'',description))
    conn.commit()
    print('Demo account: demo@lifesync.test / LifeSync2026')
