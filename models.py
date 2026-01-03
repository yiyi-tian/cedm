from datetime import datetime
from flask_sqlalchemy import SQLAlchemy

db = SQLAlchemy()

# 多对多关联表：ECU和ECUGroup之间的关系
ecu_group_association = db.Table('ecu_group_association',
    db.Column('ecu_id', db.String(36), db.ForeignKey('ecus.id'), primary_key=True),
    db.Column('group_id', db.Integer, db.ForeignKey('ecu_groups.id'), primary_key=True)
)

class User(db.Model):
    __tablename__ = 'users'
    
    id = db.Column(db.Integer, primary_key=True)
    username = db.Column(db.String(50), unique=True, nullable=False)
    password = db.Column(db.String(255), nullable=False)
    role = db.Column(db.String(20), nullable=False)  # admin, operator
    created_at = db.Column(db.DateTime, default=datetime.utcnow)

class ECU(db.Model):
    __tablename__ = 'ecus'
    
    id = db.Column(db.String(36), primary_key=True)  # UUID
    name = db.Column(db.String(100), nullable=False)
    model = db.Column(db.String(50), nullable=False)
    firmware_ver = db.Column(db.String(20), nullable=False)
    status = db.Column(db.String(20), nullable=False)  # online, offline, error
    edge_node_id = db.Column(db.String(36), nullable=False)
    last_seen = db.Column(db.DateTime, default=datetime.utcnow)
    created_at = db.Column(db.DateTime, default=datetime.utcnow)
    
    # 多对多关系：ECU可以属于多个组
    groups = db.relationship('ECUGroup', secondary=ecu_group_association, back_populates='ecus')

class ECUGroup(db.Model):
    __tablename__ = 'ecu_groups'
    
    id = db.Column(db.Integer, primary_key=True)
    name = db.Column(db.String(100), unique=True, nullable=False)
    description = db.Column(db.Text, nullable=True)
    created_at = db.Column(db.DateTime, default=datetime.utcnow)
    updated_at = db.Column(db.DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)
    
    # 多对多关系：一个组可以包含多个ECU
    ecus = db.relationship('ECU', secondary=ecu_group_association, back_populates='groups')

class ECULog(db.Model):
    __tablename__ = 'ecu_logs'
    
    id = db.Column(db.Integer, primary_key=True)
    ecu_id = db.Column(db.String(36), nullable=False)
    action = db.Column(db.String(50), nullable=False)  # register, update_status, update_config
    details = db.Column(db.Text, nullable=False)
    timestamp = db.Column(db.DateTime, default=datetime.utcnow)