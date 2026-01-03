from datetime import datetime
from passlib.hash import pbkdf2_sha256
from models import db, User, ECU, ECULog, ECUGroup

def init_database(app):
    """初始化数据库"""
    db.init_app(app)
    
    with app.app_context():
        # 创建所有表
        db.create_all()
        
        # 创建默认管理员用户 (密码: admin123)
        admin_user = User.query.filter_by(username='admin').first()
        if not admin_user:
            hashed_password = pbkdf2_sha256.hash('admin123')
            admin_user = User(
                username='admin',
                password=hashed_password,
                role='admin'
            )
            db.session.add(admin_user)
            db.session.commit()
            
            print("默认管理员用户已创建: username=admin, password=admin123")