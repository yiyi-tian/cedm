#!/usr/bin/env python3
"""
ECU管理系统修复和测试脚本
用于修复系统中的问题并验证功能是否正常工作
"""

import os
import sys
import subprocess
import time
import requests
import json

# 配置
BASE_URL = 'http://127.0.0.1:8080'
ADMIN_USER = 'admin'
ADMIN_PASSWORD = 'admin123'
PROJECT_DIR = os.path.dirname(os.path.abspath(__file__))


def run_command(cmd, cwd=None, timeout=30):
    """运行命令并返回结果"""
    print(f"执行命令: {cmd}")
    try:
        result = subprocess.run(
            cmd,
            shell=True,
            cwd=cwd,
            capture_output=True,
            text=True,
            timeout=timeout
        )
        return result.returncode, result.stdout, result.stderr
    except subprocess.TimeoutExpired:
        return -1, "", f"命令执行超时 ({timeout}秒)"
    except Exception as e:
        return -1, "", f"命令执行错误: {str(e)}"


def install_dependencies():
    """安装项目依赖"""
    print("\n=== 1. 安装项目依赖 ===")
    req_file = os.path.join(PROJECT_DIR, 'requirements.txt')
    if not os.path.exists(req_file):
        print(f"错误: 未找到requirements.txt文件")
        return False
    
    code, stdout, stderr = run_command('pip install -r requirements.txt', cwd=PROJECT_DIR)
    if code != 0:
        print(f"依赖安装失败: {stderr}")
        return False
    print(f"依赖安装成功: {stdout}")
    return True


def check_flask_app():
    """检查Flask应用是否已安装"""
    print("\n=== 2. 检查Flask应用 ===")
    try:
        import flask
        print(f"Flask已安装: {flask.__version__}")
        return True
    except ImportError:
        print("Flask未安装")
        return False


def start_app():
    """启动应用"""
    print("\n=== 3. 启动ECU管理系统 ===")
    app_file = os.path.join(PROJECT_DIR, 'app.py')
    if not os.path.exists(app_file):
        print(f"错误: 未找到app.py文件")
        return False
    
    # 在后台启动应用
    cmd = f'python "{app_file}"'
    print(f"在后台启动应用: {cmd}")
    
    # 对于Windows，使用start命令启动
    if sys.platform == 'win32':
        cmd = f'start /b python "{app_file}"'
    else:
        cmd = f'nohup python "{app_file}" > app.log 2>&1 &'
    
    code, stdout, stderr = run_command(cmd, cwd=PROJECT_DIR)
    if code != 0:
        print(f"应用启动失败: {stderr}")
        return False
    
    # 等待应用启动
    print("等待应用启动...")
    time.sleep(3)
    
    # 检查应用是否运行
    try:
        response = requests.get(f'{BASE_URL}/api/auth/login', timeout=5)
        if response.status_code != 405:  # 405表示方法不允许，说明应用已启动
            print(f"应用启动成功！")
            return True
        else:
            print(f"应用启动成功，返回状态码: {response.status_code}")
            return True
    except requests.exceptions.ConnectionError:
        print("应用启动失败，无法连接！")
        return False


def test_login():
    """测试登录功能"""
    print("\n=== 4. 测试登录功能 ===")
    try:
        login_data = {
            'username': ADMIN_USER,
            'password': ADMIN_PASSWORD
        }
        
        response = requests.post(
            f'{BASE_URL}/api/auth/login',
            json=login_data,
            headers={'Content-Type': 'application/json'},
            timeout=5
        )
        
        if response.status_code == 200:
            data = response.json()
            token = data.get('token')
            if token:
                print(f"✅ 登录成功！")
                print(f"用户名: {data['user']['username']}")
                print(f"角色: {data['user']['role']}")
                print(f"令牌前20位: {token[:20]}...")
                return token
            else:
                print(f"❌ 登录失败: 未返回令牌")
                return None
        else:
            print(f"❌ 登录失败: 状态码 {response.status_code}")
            print(f"响应内容: {response.text}")
            return None
    except Exception as e:
        print(f"❌ 登录测试失败: {str(e)}")
        return None


def test_create_ecu(token):
    """测试创建ECU功能"""
    print("\n=== 5. 测试创建ECU功能 ===")
    if not token:
        print("❌ 无法测试，缺少令牌")
        return False
    
    try:
        ecu_data = {
            'name': 'ECU-Test',
            'model': 'Model-X',
            'firmware_ver': '1.0.0',
            'edge_node_id': 'node-test'
        }
        
        headers = {
            'Authorization': f'Bearer {token}',
            'Content-Type': 'application/json'
        }
        
        response = requests.post(
            f'{BASE_URL}/api/ecus',
            json=ecu_data,
            headers=headers,
            timeout=5
        )
        
        if response.status_code == 201:
            data = response.json()
            print(f"✅ ECU创建成功！")
            print(f"ECU ID: {data['id']}")
            print(f"ECU名称: {data['name']}")
            print(f"状态: {data['status']}")
            return True
        else:
            print(f"❌ ECU创建失败: 状态码 {response.status_code}")
            print(f"响应内容: {response.text}")
            return False
    except Exception as e:
        print(f"❌ ECU创建测试失败: {str(e)}")
        return False


def test_get_ecus(token):
    """测试获取ECU列表功能"""
    print("\n=== 6. 测试获取ECU列表功能 ===")
    if not token:
        print("❌ 无法测试，缺少令牌")
        return False
    
    try:
        headers = {
            'Authorization': f'Bearer {token}',
            'Content-Type': 'application/json'
        }
        
        response = requests.get(
            f'{BASE_URL}/api/ecus',
            headers=headers,
            timeout=5
        )
        
        if response.status_code == 200:
            data = response.json()
            print(f"✅ 获取ECU列表成功！")
            print(f"共找到 {len(data)} 个ECU")
            for ecu in data:
                print(f"- {ecu['name']} (ID: {ecu['id']}, 状态: {ecu['status']})")
            return True
        else:
            print(f"❌ 获取ECU列表失败: 状态码 {response.status_code}")
            print(f"响应内容: {response.text}")
            return False
    except Exception as e:
        print(f"❌ 获取ECU列表测试失败: {str(e)}")
        return False


def main():
    """主函数"""
    print("ECU管理系统修复和测试脚本")
    print("=" * 50)
    
    # 步骤1: 安装依赖
    if not install_dependencies():
        print("\n错误: 依赖安装失败，无法继续")
        return 1
    
    # 步骤2: 检查Flask应用
    if not check_flask_app():
        print("\n错误: Flask未安装，无法继续")
        return 1
    
    # 步骤3: 启动应用
    if not start_app():
        print("\n错误: 应用启动失败，无法继续")
        return 1
    
    # 步骤4: 测试登录
    token = test_login()
    if not token:
        print("\n错误: 登录失败，无法继续测试")
        return 1
    
    # 步骤5: 测试创建ECU
    if not test_create_ecu(token):
        print("\n错误: ECU创建失败")
        return 1
    
    # 步骤6: 测试获取ECU列表
    if not test_get_ecus(token):
        print("\n错误: 获取ECU列表失败")
        return 1
    
    # 生成PowerShell脚本
    generate_powershell_script(token)
    
    print("\n" + "=" * 50)
    print("🎉 所有测试通过！系统已修复并正常工作")
    print(f"应用运行在: {BASE_URL}")
    print("使用以下命令测试API:")
    print(f"1. 登录: python -c \"import requests; print(requests.post('{BASE_URL}/api/auth/login', json={{'username': 'admin', 'password': 'admin123'}}).json())\"")
    print("2. 查看生成的PowerShell脚本: run_ecm_tests.ps1")
    print("=" * 50)
    return 0


def generate_powershell_script(token):
    """生成PowerShell测试脚本"""
    # 创建一个简单的PowerShell脚本，不使用复杂的字符串拼接
    ps_content = '''# ECU管理系统测试脚本
# 使用方法：直接在PowerShell中执行

# 1. 登录获取令牌
Write-Host "1. 登录获取令牌..." -ForegroundColor Yellow
$loginResponse = Invoke-WebRequest -Uri http://127.0.0.1:8080/api/auth/login -Method POST -Headers @{"Content-Type"="application/json"} -Body '{"username": "admin", "password": "admin123"}' -UseBasicParsing
$loginData = $loginResponse.Content | ConvertFrom-Json
$token = $loginData.token

if (-not $token) {
    Write-Host "❌ 登录失败，未获取到令牌！" -ForegroundColor Red
    exit 1
}
Write-Host "✅ 登录成功！" -ForegroundColor Green
Write-Host "用户名："$loginData.user.username -ForegroundColor Green
Write-Host "角色："$loginData.user.role -ForegroundColor Green
Write-Host "令牌前20位："$token.Substring(0, 20)"..." -ForegroundColor Green

# 2. 创建ECU
Write-Host "\n2. 创建ECU设备..." -ForegroundColor Yellow
$headers = @{
    "Authorization" = "Bearer $token"
    "Content-Type" = "application/json"
}

$ecuData = @{
    "name" = "ECU-PowerShell"
    "model" = "Model-X"
    "firmware_ver" = "1.0.0"
    "edge_node_id" = "node-powershell"
} | ConvertTo-Json

$createResponse = Invoke-WebRequest -Uri http://127.0.0.1:8080/api/ecus -Method POST -Headers $headers -Body $ecuData -UseBasicParsing

if ($createResponse.StatusCode -eq 201) {
    $createdEcu = $createResponse.Content | ConvertFrom-Json
    Write-Host "✅ ECU创建成功！" -ForegroundColor Green
    Write-Host "ECU ID："$createdEcu.id -ForegroundColor Green
    Write-Host "ECU名称："$createdEcu.name -ForegroundColor Green
    
    # 3. 获取所有ECU
    Write-Host "\n3. 获取所有ECU..." -ForegroundColor Yellow
    $getResponse = Invoke-WebRequest -Uri http://127.0.0.1:8080/api/ecus -Method GET -Headers $headers -UseBasicParsing
    $ecus = $getResponse.Content | ConvertFrom-Json
    Write-Host "✅ 获取ECU列表成功！" -ForegroundColor Green
    Write-Host "共找到"$ecus.Count"个ECU" -ForegroundColor Green
    $ecus | Format-Table -Property id, name, model, status -AutoSize
} else {
    Write-Host "❌ ECU创建失败，状态码："$createResponse.StatusCode -ForegroundColor Red
    Write-Host "响应内容："$createResponse.Content -ForegroundColor Red
}

Write-Host "\n=" * 50 -ForegroundColor Cyan
Write-Host "🎉 测试完成！" -ForegroundColor Green
'''    
    
    ps_file = os.path.join(PROJECT_DIR, 'run_ecm_tests.ps1')
    with open(ps_file, 'w', encoding='utf-8') as f:
        f.write(ps_content)
    print(f"\n✅ PowerShell测试脚本已生成: {ps_file}")
    return ps_file


if __name__ == '__main__':
    sys.exit(main())
