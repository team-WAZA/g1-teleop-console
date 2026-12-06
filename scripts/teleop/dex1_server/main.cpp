#include <sstream>
#include <climits>
#include <cstdlib>
#include <chrono>
#include <algorithm>
#include <unitree/idl/go2/MotorCmds_.hpp>
#include <unitree/idl/go2/MotorStates_.hpp>
#include <unitree/common/thread/thread.hpp>
#include "dds/Publisher.h"
#include "dds/Subscription.h"

#include "unitreeMotor/unitreeMotor.h"
#include "serialPort/SerialPort.h"

#include "param.h"
#include <map>
#include <memory>
#include <spdlog/spdlog.h>
#include <unistd.h>
#include <iostream>
#include <vector>
#include <string>
#include <filesystem>

#ifndef G1TC_DEX1_MAX_DQ
#define G1TC_DEX1_MAX_DQ 2.0f   // rad/s; override with -DG1TC_DEX1_MAX_DQ=<value>f
#endif

// Function to list available serial ports
std::vector<std::string> getAvailableSerialPorts() {
    std::vector<std::string> ports;
    constexpr const char* kSupportedPrefixes[] = {
        "/dev/ttyUSB",
        "/dev/ttyCH343USB", // support new serial hub
        "/dev/ttyACM", // support unitree H2
    };

    for (const auto& entry : std::filesystem::directory_iterator("/dev")) {
        std::string path = entry.path().string();
        for (const char* prefix : kSupportedPrefixes) {
            if (path.rfind(prefix, 0) == 0) {
                ports.push_back(path);
                break;
            }
        }
    }
    spdlog::info("Available Serial Ports: {}", fmt::join(ports, ", "));

    return ports;
}

// Motor control unit, handles dds command subscription, state publishing, and serial communication
class MotorUnit {
public:
    MotorUnit(int id, std::shared_ptr<SerialPort> serial, const std::string& cmdTopic, const std::string& stateTopic)
        : id_(id), serial_(serial), cmdTopic_(cmdTopic), stateTopic_(stateTopic) {

        cmd_.id = id_;
        cmd_.q = cmd_.dq = cmd_.tau = cmd_.kp = cmd_.kd = 0.0f;
        cmd_.timeout = 0;
        state_.q = state_.dq = state_.tau = 0.0f;
        state_.temp = 0;
        state_.merror = 0;
        cmd_.motorType = MotorType::M4010;
        cmd_.mode = queryMotorMode(cmd_.motorType, MotorMode::BRAKE);
        state_.motorType = cmd_.motorType;
        gear_ratio_ = queryGearRatio(cmd_.motorType);

        sub_ = std::make_shared<unitree::robot::SubscriptionBase<unitree_go::msg::dds_::MotorCmds_>>(cmdTopic_);
        pub_ = std::make_shared<unitree::robot::RealTimePublisher<unitree_go::msg::dds_::MotorStates_>>(stateTopic_);
        sub_->msg_.cmds().resize(1);
        pub_->msg_.states().resize(1);

        thread_ = std::make_unique<unitree::common::RecurrentThread>(2000, [&]() { this->loop_(); });
    }

private:
    void loop_() {
        if (sub_->isTimeout()) {
            cmd_.mode = queryMotorMode(cmd_.motorType, MotorMode::BRAKE);
            cmd_.kp = cmd_.kd = cmd_.q = cmd_.dq = cmd_.tau = 0.0f;
            cmd_.timeout = 1;
            q_lim_ready_ = false;
        } 
        else {
            auto& msg = sub_->msg_.cmds()[0];
            cmd_.mode = queryMotorMode(cmd_.motorType, MotorMode::FOC);
            cmd_.kp = msg.kp() / (gear_ratio_ * gear_ratio_);
            cmd_.kd = msg.kd() / (gear_ratio_ * gear_ratio_);
            cmd_.q = msg.q() * gear_ratio_;
            cmd_.dq = msg.dq() * gear_ratio_;
            cmd_.tau = msg.tau() / gear_ratio_;
            cmd_.timeout = 0;
            if (!state_ok_) {
                cmd_.kp = cmd_.kd = cmd_.tau = cmd_.q = cmd_.dq = 0.0f;
            } else {
                const auto now_ = std::chrono::steady_clock::now();
                if (!q_lim_ready_) { q_lim_ = state_.q / gear_ratio_; q_lim_t_ = now_; q_lim_ready_ = true; }
                float dt_ = std::chrono::duration<float>(now_ - q_lim_t_).count();
                q_lim_t_ = now_;
                dt_ = std::min(std::max(dt_, 0.0f), 0.02f);
                const float want_ = std::min(std::max((float)msg.q(), kQMin), kQMax);
                const float step_ = kMaxDq * dt_;
                q_lim_ += std::min(std::max(want_ - q_lim_, -step_), step_);
                cmd_.q = q_lim_ * gear_ratio_;
                cmd_.dq = 0.0f;
            }
        }

        const bool ok = serial_->sendRecv(&cmd_, &state_);
        if (!ok && (++fail_count_ % 500) == 1)
            spdlog::warn("[id {}] sendRecv failed (count {}), last q {:.4f}", id_, fail_count_, state_.q / gear_ratio_);
        if (ok) state_ok_ = true;
        if (ok && state_.merror != last_merror_) {
            spdlog::warn("[id {}] MError 0x{:x} -> 0x{:x}, q {:.4f}, temp {}, cmd q {:.4f} kp {:.3f} timeout {}", id_, last_merror_, state_.merror, state_.q / gear_ratio_, state_.temp, cmd_.q / gear_ratio_, cmd_.kp, cmd_.timeout);
            last_merror_ = state_.merror;
        }
        if (pub_->trylock()) {
            pub_->msg_.states()[0].q() = state_.q / gear_ratio_;
            pub_->msg_.states()[0].dq() = state_.dq / gear_ratio_;
            pub_->msg_.states()[0].tau_est() = state_.tau * gear_ratio_;
            pub_->msg_.states()[0].temperature() = static_cast<uint8_t>(std::clamp(state_.temp, 0, 255));
            pub_->msg_.states()[0].reserve()[0] = static_cast<uint32_t>(state_.merror);
            pub_->unlockAndPublish();
        }
    }

    int id_;
    float gear_ratio_;
    std::string cmdTopic_, stateTopic_;
    std::shared_ptr<SerialPort> serial_;
    MotorCmd cmd_;
    MotorData state_;
    int last_merror_ = 0;
    unsigned long fail_count_ = 0;
    // LIMIT: rate limit of the commanded q [output rad/s]. Default 2.0 (one full-stroke round trip >= ~5 s). Raise it only at build time:
    // G1TC_DEX1_MAX_DQ=5.5 bash build.sh  (see README.md). Client speed tiers above this value are clamped to it.
    static constexpr float kMaxDq = G1TC_DEX1_MAX_DQ;      // output rad/s (compile-time, no runtime override)
    static constexpr float kQMin = 0.05f, kQMax = 5.2f;    // commanded q is clamped to this range (output rad)
    float q_lim_ = 0.0f;
    bool q_lim_ready_ = false;
    bool state_ok_ = false;
    std::chrono::steady_clock::time_point q_lim_t_;
    std::shared_ptr<unitree::robot::SubscriptionBase<unitree_go::msg::dds_::MotorCmds_>> sub_;
    std::shared_ptr<unitree::robot::RealTimePublisher<unitree_go::msg::dds_::MotorStates_>> pub_;
    std::unique_ptr<unitree::common::RecurrentThread> thread_;
};

// Main server class, handles motor detection, DDS setup, and calibration
class Dex1GripperServer {
public:
    // Constructor attempts to detect motors on provided serial ports
    Dex1GripperServer(const std::vector<std::string>& ports) {
        bool found = false;
        for (int attempt = 0; attempt < 3 && !found; ++attempt) {
            detectMotors_(ports);
            found = !motors_.empty();
            if (!found) {
                usleep(50000);
            }
        }
        if (!found) {
            spdlog::error("Motors not found after multiple attempts.");
            exit(1);
        }
    }
    // Set up DDS publishers and subscribers for each detected motor
    void runDDS() {
        // Initialize DDS for each detected motor
        for (auto& [slot, motor_info] : motors_) {
            const int id = motor_info.motor_id;
            std::string side = (slot == 0) ? "right" : "left";
            std::string cmdTopic = "rt/dex1/" + side + "/cmd";
            std::string stateTopic = "rt/dex1/" + side + "/state";
            motor_info.unit = std::make_unique<MotorUnit>(id, motor_info.serial, cmdTopic, stateTopic);
        }
    }

    void calibrate() {
        char key;
        int total = motors_.size();
        int index = 1;
        for (auto& [slot, motor_info] : motors_) {
            const int id = motor_info.motor_id;
            std::string side = (slot == 0) ? "right" : "left";
            spdlog::info("========== Motor Calibration (Motor {} (index) of {} (total)) ==========", index, total);
            spdlog::info("  - Motor ID: {}, \t Side: {}, \t Port: {}", id, side, motor_info.port_name);
            spdlog::info("Please manually close the gripper tightly. \n \t\t\t\t Then press 's' + Enter to calibrate, or any other key to skip.");
            std::cout << "> ";
            std::cin >> key;
            if (key == 's'|| key == 'S') {
                spdlog::info("Calibrating motor {}...", id);
                bool res = motor_info.serial->calibration(MotorType::M4010, id, 0.0f, 322 * (M_PI / 180.));
                if (res)
                    spdlog::info("Motor {} calibration successful.", id);
                else
                    spdlog::error("Motor {} calibration failed.", id);
            } else {
                spdlog::info("Skipped calibration for motor {}.", id);
            }
            ++index;
        }
        spdlog::info("Calibration process completed.");
        exit(0);
    }

private:
    struct MotorInfo {
        std::shared_ptr<SerialPort> serial;
        std::string port_name;
        std::unique_ptr<MotorUnit> unit;
        int motor_id = -1;
    };

    std::map<int, MotorInfo> motors_; // key: motor id, value: MotorInfo(serial, port name, MotorUnit)

    // Attempt to detect motors on the given serial ports
    void detectMotors_(const std::vector<std::string>& ports) {
        // ===================== Silence begin =====================
        // Temporarily redirect stdout to /dev/null
        // This is only to suppress unwanted console output from serial->sendRecv()

        // int saved_stdout = dup(STDOUT_FILENO);
        // int null_fd = open("/dev/null", O_WRONLY);
        // dup2(null_fd, STDOUT_FILENO);
        // close(null_fd);

        // ===================== Silence begin =====================

        for (size_t slot = 0; slot < ports.size() && slot < 2; ++slot) {
            const auto& port = ports[slot];
            if (port.empty() || port == "-") continue;
            auto serial = std::make_shared<SerialPort>(port.c_str());
            for (int id = 0; id <= 14; ++id) {
                MotorCmd cmd;
                MotorData data;
                cmd.motorType = MotorType::M4010;
                cmd.id = id;
                cmd.mode = queryMotorMode(cmd.motorType, MotorMode::FOC);
                // MotorCmd() leaves q/dq/tau/kp/kd/timeout uninitialized: zero them so the detection frame cannot move the hand.
                cmd.q = cmd.dq = cmd.tau = cmd.kp = cmd.kd = 0.0f;
                cmd.timeout = 0;
                data.motorType = cmd.motorType;
                usleep(200);
                if (serial->sendRecv(&cmd, &data)) {
                    motors_[(int)slot] = { serial, port, nullptr, id };
                    break;
                }
            }
        }

        // ===================== Silence end =====================
        // Restore original stdout

        // dup2(saved_stdout, STDOUT_FILENO);
        // close(saved_stdout);
        
        // ===================== Silence end =====================
        
        if (!motors_.empty()) {
            spdlog::info("Detected motors:");
            for (const auto& [slot, motor_info] : motors_) {
                const int id = motor_info.motor_id;
                std::string side = (slot == 0) ? "right" : "left";
                std::string cmdTopic = "rt/dex1/" + side + "/cmd";
                std::string stateTopic = "rt/dex1/" + side + "/state";
                spdlog::info("  - Motor ID: {} \t Side: {} \t Port: {} \t cmdTopic: {} \t stateTopic: {}", id, side, motor_info.port_name, cmdTopic, stateTopic);
            }
        }
    }
};

int main(int argc, char** argv) {
    auto vm = param::helper(argc, argv);
    unitree::robot::ChannelFactory::Instance()->Init(0, vm["network"].as<std::string>());

    // slot 0 = right, slot 1 = left. The SDK cannot open a symlink, so resolve with realpath.
    std::vector<std::string> ports;
    {
        std::string spec = std::getenv("DEX1_PORTS") ? std::getenv("DEX1_PORTS") : "/dev/rcom_ch1,/dev/rcom_ch2";
        std::stringstream ss(spec);
        std::string item;
        while (std::getline(ss, item, ',')) {
            char buf[PATH_MAX];
            ports.push_back((item == "-" || item.empty()) ? "-" : (realpath(item.c_str(), buf) ? std::string(buf) : item));
        }
        spdlog::info("Ports (right,left): {}", fmt::join(ports, ", "));
    }
    if (ports.empty()) {
        spdlog::warn("No ttyUSB serial ports found.");
        return 0;
    }

    Dex1GripperServer server(ports);

    if (vm.count("calibration")) {
        server.calibrate();
        return 0;
    }

    if (std::getenv("DEX1_DETECT_ONLY")) { spdlog::info("DETECT-ONLY: exiting before runDDS."); return 0; }
    server.runDDS();
    spdlog::info("Dex1-1 Gripper Server started.");

    while (true) sleep(1);
    return 0;
}