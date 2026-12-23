# 测试网卡在dpdk-testpmd下的性能

## 开发语言

**python**

## 测试拓扑

- 仪表： 2x25GE网卡，运行pktgen发包
- DUT： 2x25GE网卡
- 仪表1口与DUT 1口对接，仪表2口与DUT 2口对接

## 测试仪表-pktgen

- 通过配置文件管理仪表相关配置
    - 仪表服务器IP
    - 仪表服务器账号
    - 仪表服务器密码（可选）
    - pktgen启动命令


```bash
# 常用命令

# 配置2个端口的流量
range 0 dst mac start da12:3456:7800
range 0 src mac start ca00:0000:0001
range 0 src ip start 10.10.0.0
range 0 src ip min 10.10.0.0
range 0 src ip max 10.255.255.255
range 0 src ip inc 0.0.0.1
range 0 dst ip start 192.168.0.0
range 0 dst ip min 192.168.0.0
range 0 dst ip max 192.255.255.255
range 0 dst ip inc 0.0.0.0
enable 0 range

range 1 dst mac start da12:3456:7800
range 1 src mac start ca00:0000:0001
range 1 src ip start 10.10.0.0
range 1 src ip min 10.10.0.0
range 1 src ip max 10.255.255.255
range 1 src ip inc 0.0.0.1
range 1 dst ip start 192.168.0.0
range 1 dst ip min 192.168.0.0
range 1 dst ip max 192.255.255.255
range 1 dst ip inc 0.0.0.0
enable 1 range

# 配置报文长度
range 0 size start 64
range 0 size min   64
range 0 size max   64
range 0 size increment 0
set 0 size 64

range 1 size start 64
range 1 size min   64
range 1 size max   64
range 1 size increment 0
set 1 size 64

# 开始发包
str  # 全部端口开始发包
stp  # 暂停全部端口发包
start 0 # 0端口开始发包
stop 0 # 0端口暂停发包

```

## DUT

- 一个总的配置文件，保存如下信息
    - DUT IP
    - DUT 用户名
    - DUT 密码（可选）
    - dpdk-testpmd可执行程序路径（可选，默认不带路径启动）
    - 被测网卡的pcie地址，2个

- 每个case一个python文件+一个配置文件
- 一个公共入口，支持如下指令
    - --list，显示当前支持的测试case
    - --run [id],[$id]..., 运行某些case，不加参数表示运行全部case
    - --result $path，运行结果保存的路径，默认当前路径

- 每个case的配置文件
    - case描述
    - 启动参数
        - eal参数
        - dpdk-testpmd参数
    - Tester发包时长
    - 测试包长

**开发时注意，多个case之间可复用的代码统一成公共接口，禁止重复造轮子**
**启动参数支持多组，当有多组启动参数时，需要遍历每组启动参数都测一遍**
**测试包长可以是一个数组**


## case

### case1

- 描述：**单口rxonly性能测试**
- 测试目的： 测试单口在不同包长下的接收性能
- 测试步骤：
    1. 启动DUT dpdk-testpmd
    2. Tester配置发包的包长
    3. 清除统计计数，Tester持续发包一定时间（看配置文件），记录10次 show port stats all的数据
    4. Tester停止发包，记录show fwd stats all和show port xstats all的数据
    5. Tester遍历要测试的全部包长，循环步骤2-3

### case2

- 描述：**单口txonly性能测试**
- 测试目的： 测试单口在不同包长下的发送性能
- 测试步骤：
    1. 启动DUT dpdk-testpmd
    2. 清除统计计数，DUT设置发包长度，开始持续发包一定时间（看配置文件），记录10次 show port stats all的数据
    3. DUT停止发包，记录show fwd stats all和show port xstats all的数据
    4. Tester遍历要测试的全部包长，循环步骤2-3

### case3

- 描述：**单口io性能测试**
- 测试目的： 测试单口在不同包长下的转发性能
- 测试步骤：
    1. 启动DUT dpdk-testpmd
    2. Tester配置发包的包长
    3. 清除统计计数，Tester持续发包一定时间（看配置文件），记录10次 show port stats all的数据
    4. Tester停止发包，记录show fwd stats all和show port xstats all的数据
    5. Tester遍历要测试的全部包长，循环步骤2-3

**单口用例要根据配置文件的eal参数，解析出使用了哪个端口，Tester使用对应端口发包**

### case4

- 描述：**双口rxonly性能测试**
- 测试目的： 测试单口在不同包长下的接收性能
- 测试步骤：
    1. 启动DUT dpdk-testpmd
    2. Tester配置发包的包长
    3. 清除统计计数，Tester持续发包一定时间（看配置文件），记录10次 show port stats all的数据
    4. Tester停止发包，记录show fwd stats all和show port xstats all的数据
    5. Tester遍历要测试的全部包长，循环步骤2-3

### case5

- 描述：**双口txonly性能测试**
- 测试目的： 测试单口在不同包长下的发送性能
- 测试步骤：
    1. 启动DUT dpdk-testpmd
    2. 清除统计计数，DUT设置发包长度，开始持续发包一定时间（看配置文件），记录10次 show port stats all的数据
    3. DUT停止发包，记录show fwd stats all和show port xstats all的数据
    4. Tester遍历要测试的全部包长，循环步骤2-3

### case6

- 描述：**双口io性能测试**
- 测试目的： 测试单口在不同包长下的转发性能
- 测试步骤：
    1. 启动DUT dpdk-testpmd
    2. Tester配置发包的包长
    3. 清除统计计数，Tester持续发包一定时间（看配置文件），记录10次 show port stats all的数据
    4. Tester停止发包，记录show fwd stats all和show port xstats all的数据
    5. Tester遍历要测试的全部包长，循环步骤2-3

