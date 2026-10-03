"""
多模型对比训练脚本
训练至少3个模型（LSTM、Transformer、Enhanced Transformer）并对比结果
"""
import torch
import torch.nn as nn
from torch.utils.data import DataLoader, TensorDataset
import numpy as np
import pandas as pd
import os
import sys
from datetime import datetime, timedelta
import warnings
warnings.filterwarnings("ignore")

from pathlib import Path

_REPO_ROOT = Path(__file__).resolve().parents[1]
if str(_REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(_REPO_ROOT))

from src.config import TRADING_DATA_DIR
from src.strategies import llm_strategy
from src.strategies.large_transformer_strategy import LargeTradingTransformer, LargeTransformerStrategy
from src.strategies.enhanced_transformer_strategy import EnhancedTradingTransformer, EnhancedTransformerStrategy
from src.strategies.transformer_with_profit import TradingTransformerWithProfit
from src.strategies.gru_with_profit import TradingGRUWithProfit
from src.strategies.enhanced_transformer_with_profit import EnhancedTradingTransformerWithProfit
from src.strategies.enhanced_transformer_improved import ImprovedEnhancedTradingTransformerWithProfit
from src.strategies.enhanced_transformer_regularized import RegularizedEnhancedTradingTransformerWithProfit, LabelSmoothingCrossEntropy
from src.strategies.focal_loss import FocalLoss
from src.strategies.enhanced_transformer_with_profit import EnhancedTradingTransformerWithProfit
from src.strategies.data_augmentation import TradingDataAugmentation
from src.strategies.advanced_data_augmentation import AdvancedDataAugmentation
from src.strategies.moe_transformer import MoETradingTransformerWithProfit
from src.algorithm_version import get_current_version

_real_cuda_available = torch.cuda.is_available

MODEL_TRAINERS = {
    "lstm": "train_lstm_model",                  # best_lstm_improved.pth
    "transformer": "train_transformer_model",    # best_transformer_with_profit.pth
    "gru": "train_gru_model",                    # best_gru_with_profit.pth
    "enhanced": "train_enhanced_transformer_model",  # best_enhanced_transformer_peft.pth
    "moe": "train_moe_transformer_model",        # best_moe_transformer.pth
}

class ModelComparisonTrainer:
    """多模型对比训练器"""
    
    def __init__(self, data_dir=TRADING_DATA_DIR, data_file=None, seq_length=None, max_samples=150000,
                 epochs=50, models=None, device=None, gpu_until=None):
        self.data_dir = data_dir
        self.data_file = data_file
        self.seq_length = seq_length
        self.max_samples = max_samples
        self.epochs = epochs
        self.models = models or list(MODEL_TRAINERS)
        self.forced_device = device
        self.gpu_until = gpu_until
        self.device = None
        self._refresh_device()
        
        # 模型结果存储
        self.results = {}
        
    def _refresh_device(self):
        """每个模型开训前重新选设备：--device 强制；过了 --gpu-until 时刻、或没有 GPU 时用 CPU。"""
        use_cuda = _real_cuda_available()
        if self.forced_device:
            use_cuda = self.forced_device == 'cuda' and use_cuda
        elif self.gpu_until and datetime.now().strftime('%H:%M') >= self.gpu_until:
            use_cuda = False
        # 策略类在构造时各自用 torch.cuda.is_available() 选设备，这里统一拦住
        torch.cuda.is_available = (lambda: True) if use_cuda else (lambda: False)
        self.device = torch.device('cuda' if use_cuda else 'cpu')
        print(f"🖥️  训练设备: {self.device}")

    def load_training_data(self):
        if self.data_file:
            return self._load_data_file(self.data_file)
        return self._load_latest_training_data()

    def _load_data_file(self, path):
        """--data 指定的文件：已是多周期特征表就直接用；是 1 分钟 OHLCV 就先转换。"""
        path = os.path.expanduser(path)
        df = pd.read_csv(path, nrows=5)
        if 'price_current' in df.columns:
            df = pd.read_csv(path)
        else:
            from scripts.build_training_table import load_ohlcv, build_table
            print(f"{path} 是 OHLCV，先转换成多周期特征表")
            df = build_table(load_ohlcv(path))
        if 'current_position' not in df.columns:
            df['current_position'] = 0
        print(f"加载数据文件: {path}，形状 {df.shape}")
        self._feats_cache = path + '.feats_hybrid.npy'
        self._feats_source = path
        return df

    def _load_latest_training_data(self):
        """加载训练数据"""
        print("\n" + "="*70)
        print("加载训练数据")
        print("="*70)
        
        # 查找最新的训练数据文件（优先选择数据量大的）
        data_files = [f for f in os.listdir(self.data_dir) if f.startswith('training_data_multitimeframe_') and f.endswith('.csv')]
        if not data_files:
            # 兜底：尝试使用 data/processed/ 下的 train.csv
            repo_root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
            processed_train = os.path.join(repo_root, 'data', 'processed', 'train.csv')
            if os.path.exists(processed_train):
                print(f"⚠️  未找到 training_data_multitimeframe_*.csv，使用兜底数据: {processed_train}")
                df = pd.read_csv(processed_train)
                if 'current_position' not in df.columns:
                    df['current_position'] = 0
                print(f"数据形状: {df.shape}")
                print(f"数据列: {df.columns.tolist()[:10]}...")
                return df
            raise FileNotFoundError(
                f"未找到训练数据文件（{self.data_dir}/training_data_multitimeframe_*.csv 为空，"
                f"且 {processed_train} 也不存在）。请先运行 scripts/merge_recent_data_and_train.py 生成数据。"
            )
        
        # 优先选择合并后的数据文件（merged），如果没有则选择数据量最大的文件
        merged_files = [f for f in data_files if 'merged' in f]
        if merged_files:
            # 选择最新的合并文件
            latest_file = max(merged_files, key=lambda f: os.path.getmtime(os.path.join(self.data_dir, f)))
        else:
            # 优先选择数据量大的文件（排除extended文件）
            regular_files = [f for f in data_files if 'extended' not in f]
            if regular_files:
                file_sizes = {f: os.path.getsize(os.path.join(self.data_dir, f)) for f in regular_files}
                latest_file = max(file_sizes, key=file_sizes.get)
            else:
                file_sizes = {f: os.path.getsize(os.path.join(self.data_dir, f)) for f in data_files}
                latest_file = max(file_sizes, key=file_sizes.get)
        data_path = os.path.join(self.data_dir, latest_file)
        
        print(f"加载数据文件: {latest_file}")
        df = pd.read_csv(data_path)
        
        if 'current_position' not in df.columns:
            df['current_position'] = 0
        
        print(f"数据形状: {df.shape}")
        print(f"数据列: {df.columns.tolist()[:10]}...")
        
        return df
    
    def prepare_data_for_model(self, df, model_type='lstm', seq_length=50, horizon=120):
        """为不同模型准备数据。每行特征只算一次，再用滑动窗口切序列。

        标签：未来 horizon 根内最大涨幅/跌幅超过 0.3% 且两者相差 ≥0.2% 时为买(1)/卖(2)，否则不操作(0)。
        训练/验证按时间 80/20 切分，中间空出 horizon 根，避免标签跨界泄漏。
        """
        print(f"\n为{model_type}模型准备数据（序列长度={seq_length}）...")
        strategy = llm_strategy.LLMTradingStrategy(mode='hybrid', predict_profit=True)
        df = df.reset_index(drop=True)
        cache = getattr(self, '_feats_cache', None)
        source = getattr(self, '_feats_source', None)
        if cache and os.path.exists(cache) and os.path.getmtime(cache) >= os.path.getmtime(source) \
                and np.load(cache, mmap_mode='r').shape[0] == len(df):
            print(f"复用特征缓存 {cache}")
            feats = np.load(cache)
        else:
            feats = np.asarray([strategy.prepare_features(row) for _, row in df.iterrows()], dtype=np.float32)
            if cache:
                np.save(cache, feats)
        feats = np.nan_to_num(feats, nan=0.0, posinf=0.0, neginf=0.0)
        price = df['price_current'].to_numpy(dtype=np.float64)
        n = len(df)

        fut = pd.Series(price[::-1])
        # 位置 i 的未来窗口为 (i, i+horizon]
        fut_max = fut.rolling(horizon, min_periods=horizon).max()[::-1].shift(-1).to_numpy()
        fut_min = fut.rolling(horizon, min_periods=horizon).min()[::-1].shift(-1).to_numpy()
        buy_profit = (fut_max - price) / price
        sell_profit = (price - fut_min) / price
        label = np.zeros(n, dtype=np.int64)
        separated = np.abs(buy_profit - sell_profit) >= 0.002
        label[separated & (buy_profit > sell_profit) & (buy_profit > 0.003)] = 1
        label[separated & (sell_profit > buy_profit) & (sell_profit > 0.003)] = 2
        profit = np.where(label == 1, buy_profit, np.where(label == 2, sell_profit, 0.0)).astype(np.float32)

        ends = np.arange(seq_length - 1, n - horizon - 1)
        if len(ends) < 100:
            raise ValueError(f"数据太少：{n} 行，序列 {seq_length} + 预测窗口 {horizon} 后只剩 {len(ends)} 个样本")
        split = int(len(ends) * 0.8)
        train_ends, val_ends = ends[:split], ends[split + horizon:]
        cap_train = int(self.max_samples * 0.8) if self.max_samples else len(train_ends)
        cap_val = int(self.max_samples * 0.2) if self.max_samples else len(val_ends)
        if len(train_ends) > cap_train:
            train_ends = train_ends[np.linspace(0, len(train_ends) - 1, cap_train).astype(int)]
        if len(val_ends) > cap_val:
            val_ends = val_ends[np.linspace(0, len(val_ends) - 1, cap_val).astype(int)]

        windows = np.lib.stride_tricks.sliding_window_view(feats, seq_length, axis=0)  # (n-seq+1, F, seq)

        def take(idx):
            X = np.ascontiguousarray(windows[idx - seq_length + 1].transpose(0, 2, 1))
            return X, label[idx], profit[idx]

        train, val = take(train_ends), take(val_ends)
        dist = np.bincount(train[1], minlength=3) / max(len(train[1]), 1)
        print(f"训练 X={train[0].shape}，验证 X={val[0].shape}；训练集标签占比 不操作/买/卖 = "
              f"{dist[0]:.2f}/{dist[1]:.2f}/{dist[2]:.2f}")
        return train, val

    def train_lstm_model(self, train_data, val_data, seq_length=50):
        """训练LSTM模型（改进版）"""
        print("\n" + "="*70)
        print("训练LSTM模型（改进版）")
        print("="*70)
        
        X_train, y_train, y_profit_train = train_data
        X_val, y_val, y_profit_val = val_data
        
        # 创建改进的LSTM策略（使用MSELoss）
        strategy = llm_strategy.LLMTradingStrategy(mode='hybrid', predict_profit=True)
        strategy._seq_length = seq_length
        
        # 设置损失函数（动作分类和收益率预测）
        strategy.criterion = nn.CrossEntropyLoss()  # 动作分类损失
        strategy.profit_criterion = nn.MSELoss()  # 收益率损失（使用MSELoss）
        
        # 准备数据
        train_dataset = TensorDataset(
            torch.tensor(X_train, dtype=torch.float32),
            torch.tensor(y_train, dtype=torch.long),
            torch.tensor(y_profit_train, dtype=torch.float32)
        )
        val_dataset = TensorDataset(
            torch.tensor(X_val, dtype=torch.float32),
            torch.tensor(y_val, dtype=torch.long),
            torch.tensor(y_profit_val, dtype=torch.float32)
        )
        
        # 根据序列长度动态调整批次大小（长序列需要更小的批次）
        if seq_length >= 500:
            batch_size = 8  # 长序列使用小批次
        elif seq_length >= 300:
            batch_size = 16
        else:
            batch_size = 32
        
        train_loader = DataLoader(train_dataset, batch_size=batch_size, shuffle=True)
        val_loader = DataLoader(val_dataset, batch_size=batch_size, shuffle=False)
        
        # 训练模型
        best_val_acc = 0
        best_val_profit_mae = float('inf')
        patience = 10
        patience_counter = 0
        
        for epoch in range(self.epochs):
            # 训练阶段
            strategy.model.train()
            train_loss = 0
            train_correct = 0
            train_total = 0
            train_profit_errors = []
            
            for batch_x, batch_y, batch_y_profit in train_loader:
                batch_x = batch_x.to(strategy.device)
                batch_y = batch_y.to(strategy.device)
                batch_y_profit = batch_y_profit.to(strategy.device)
                
                strategy.optimizer.zero_grad()
                model_output = strategy.model(batch_x)
                
                if isinstance(model_output, tuple) and len(model_output) >= 2:
                    action_logits = model_output[0]
                    profit = model_output[1]
                    
                    # 动作分类损失
                    action_loss = strategy.criterion(action_logits, batch_y)
                    
                    # 收益率损失（使用MSELoss）
                    profit_loss = strategy.profit_criterion(profit.squeeze(), batch_y_profit)
                    
                    # 组合损失
                    loss = action_loss + 1.0 * profit_loss
                    
                    loss.backward()
                    torch.nn.utils.clip_grad_norm_(strategy.model.parameters(), max_norm=1.0)
                    strategy.optimizer.step()
                    
                    train_loss += loss.item()
                    predictions = torch.argmax(action_logits, dim=1)
                    train_correct += (predictions == batch_y).sum().item()
                    train_total += batch_y.size(0)
                    
                    # 计算收益率误差
                    profit_errors = torch.abs(profit.squeeze() - batch_y_profit)
                    train_profit_errors.extend(profit_errors.detach().cpu().numpy().tolist())
            
            train_acc = train_correct / train_total if train_total > 0 else 0
            train_profit_mae = np.mean(train_profit_errors) if train_profit_errors else None
            
            # 验证阶段
            strategy.model.eval()
            val_loss = 0
            val_correct = 0
            val_total = 0
            val_profit_errors = []
            
            with torch.no_grad():
                for batch_x, batch_y, batch_y_profit in val_loader:
                    batch_x = batch_x.to(strategy.device)
                    batch_y = batch_y.to(strategy.device)
                    batch_y_profit = batch_y_profit.to(strategy.device)
                    
                    model_output = strategy.model(batch_x)
                    
                    if isinstance(model_output, tuple) and len(model_output) >= 2:
                        action_logits = model_output[0]
                        profit = model_output[1]
                        
                        action_loss = strategy.criterion(action_logits, batch_y)
                        profit_loss = strategy.profit_criterion(profit.squeeze(), batch_y_profit)
                        loss = action_loss + 1.0 * profit_loss
                        
                        val_loss += loss.item()
                        predictions = torch.argmax(action_logits, dim=1)
                        val_correct += (predictions == batch_y).sum().item()
                        val_total += batch_y.size(0)
                        
                        profit_errors = torch.abs(profit.squeeze() - batch_y_profit)
                        val_profit_errors.extend(profit_errors.detach().cpu().numpy().tolist())
            
            val_acc = val_correct / val_total if val_total > 0 else 0
            val_profit_mae = np.mean(val_profit_errors) if val_profit_errors else None
            
            train_profit_str = f"{train_profit_mae:.6f}" if train_profit_mae is not None else "N/A"
            val_profit_str = f"{val_profit_mae:.6f}" if val_profit_mae is not None else "N/A"
            print(f"Epoch {epoch+1}/{self.epochs}: Train Acc={train_acc:.4f}, Train Profit MAE={train_profit_str}, "
                  f"Val Acc={val_acc:.4f}, Val Profit MAE={val_profit_str}")
            
            # 保存最佳模型
            if val_acc > best_val_acc or (val_acc == best_val_acc and val_profit_mae < best_val_profit_mae):
                best_val_acc = val_acc
                best_val_profit_mae = val_profit_mae if val_profit_mae else float('inf')
                patience_counter = 0
                
                model_path = os.path.join(self.data_dir, 'best_lstm_improved.pth')
                torch.save({
                    'seq_length': seq_length,
                    'model_state_dict': strategy.model.state_dict(),
                    'optimizer_state_dict': strategy.optimizer.state_dict(),
                    'epoch': epoch,
                    'val_acc': val_acc,
                    'val_profit_mae': val_profit_mae
                }, model_path, _use_new_zipfile_serialization=False)
                print(f"  ✅ 保存最佳模型: Val Acc={val_acc:.4f}, Val Profit MAE={val_profit_mae:.6f}")
            else:
                patience_counter += 1
                if patience_counter >= patience:
                    print(f"  早停触发（patience={patience}）")
                    break
        
        self.results['lstm'] = {
            'best_val_acc': best_val_acc,
            'best_val_profit_mae': best_val_profit_mae,
            'model_path': os.path.join(self.data_dir, 'best_lstm_improved.pth')
        }
        
        return strategy
    
    def train_transformer_model(self, train_data, val_data, seq_length=50):
        """训练Transformer模型（支持收益率预测）"""
        print("\n" + "="*70)
        print("训练Transformer模型（支持收益率预测）")
        print("="*70)
        
        X_train, y_train, y_profit_train = train_data
        X_val, y_val, y_profit_val = val_data
        
        # 创建支持收益率预测的Transformer模型
        input_size = X_train.shape[2]  # 46维
        model = TradingTransformerWithProfit(
            input_size=input_size,
            nhead=8,
            num_layers=6,
            output_size=3,
            d_model=256,
            predict_profit=True
        ).to(self.device)
        
        # 优化器和损失函数
        optimizer = torch.optim.AdamW(model.parameters(), lr=0.0005, weight_decay=1e-4)
        action_criterion = nn.CrossEntropyLoss()
        profit_criterion = nn.MSELoss()
        
        # 准备数据
        train_dataset = TensorDataset(
            torch.tensor(X_train, dtype=torch.float32),
            torch.tensor(y_train, dtype=torch.long),
            torch.tensor(y_profit_train, dtype=torch.float32)
        )
        val_dataset = TensorDataset(
            torch.tensor(X_val, dtype=torch.float32),
            torch.tensor(y_val, dtype=torch.long),
            torch.tensor(y_profit_val, dtype=torch.float32)
        )
        
        # 根据序列长度动态调整批次大小（长序列需要更小的批次）
        if seq_length >= 500:
            batch_size = 8  # 长序列使用小批次
        elif seq_length >= 300:
            batch_size = 16
        else:
            batch_size = 32
        
        train_loader = DataLoader(train_dataset, batch_size=batch_size, shuffle=True)
        val_loader = DataLoader(val_dataset, batch_size=batch_size, shuffle=False)
        
        # 训练模型
        best_val_acc = 0
        best_val_profit_mae = float('inf')
        patience = 10
        patience_counter = 0
        
        for epoch in range(self.epochs):
            # 训练阶段
            model.train()
            train_loss = 0
            train_correct = 0
            train_total = 0
            train_profit_errors = []
            
            for batch_x, batch_y, batch_y_profit in train_loader:
                batch_x = batch_x.to(self.device)
                batch_y = batch_y.to(self.device)
                batch_y_profit = batch_y_profit.to(self.device)
                
                optimizer.zero_grad()
                model_output = model(batch_x)
                
                if isinstance(model_output, tuple) and len(model_output) >= 2:
                    action_logits = model_output[0]
                    profit = model_output[1]
                    
                    # 动作分类损失
                    action_loss = action_criterion(action_logits, batch_y)
                    
                    # 收益率损失
                    profit_loss = profit_criterion(profit.squeeze(), batch_y_profit)
                    
                    # 组合损失
                    loss = action_loss + 1.0 * profit_loss
                    
                    loss.backward()
                    torch.nn.utils.clip_grad_norm_(model.parameters(), max_norm=1.0)
                    optimizer.step()
                    
                    train_loss += loss.item()
                    predictions = torch.argmax(action_logits, dim=1)
                    train_correct += (predictions == batch_y).sum().item()
                    train_total += batch_y.size(0)
                    
                    # 计算收益率误差
                    profit_errors = torch.abs(profit.squeeze() - batch_y_profit)
                    train_profit_errors.extend(profit_errors.detach().cpu().numpy().tolist())
            
            train_acc = train_correct / train_total if train_total > 0 else 0
            train_profit_mae = np.mean(train_profit_errors) if train_profit_errors else None
            
            # 验证阶段
            model.eval()
            val_loss = 0
            val_correct = 0
            val_total = 0
            val_profit_errors = []
            
            with torch.no_grad():
                for batch_x, batch_y, batch_y_profit in val_loader:
                    batch_x = batch_x.to(self.device)
                    batch_y = batch_y.to(self.device)
                    batch_y_profit = batch_y_profit.to(self.device)
                    
                    model_output = model(batch_x)
                    
                    if isinstance(model_output, tuple) and len(model_output) >= 2:
                        action_logits = model_output[0]
                        profit = model_output[1]
                        
                        action_loss = action_criterion(action_logits, batch_y)
                        profit_loss = profit_criterion(profit.squeeze(), batch_y_profit)
                        loss = action_loss + 1.0 * profit_loss
                        
                        val_loss += loss.item()
                        predictions = torch.argmax(action_logits, dim=1)
                        val_correct += (predictions == batch_y).sum().item()
                        val_total += batch_y.size(0)
                        
                        profit_errors = torch.abs(profit.squeeze() - batch_y_profit)
                        val_profit_errors.extend(profit_errors.detach().cpu().numpy().tolist())
            
            val_acc = val_correct / val_total if val_total > 0 else 0
            val_profit_mae = np.mean(val_profit_errors) if val_profit_errors else None
            
            train_profit_str = f"{train_profit_mae:.6f}" if train_profit_mae is not None else "N/A"
            val_profit_str = f"{val_profit_mae:.6f}" if val_profit_mae is not None else "N/A"
            print(f"Epoch {epoch+1}/{self.epochs}: Train Acc={train_acc:.4f}, Train Profit MAE={train_profit_str}, "
                  f"Val Acc={val_acc:.4f}, Val Profit MAE={val_profit_str}")
            
            # 保存最佳模型
            if val_acc > best_val_acc or (val_acc == best_val_acc and val_profit_mae < best_val_profit_mae):
                best_val_acc = val_acc
                best_val_profit_mae = val_profit_mae if val_profit_mae else float('inf')
                patience_counter = 0
                
                model_path = os.path.join(self.data_dir, 'best_transformer_with_profit.pth')
                torch.save({
                    'seq_length': seq_length,
                    'model_state_dict': model.state_dict(),
                    'optimizer_state_dict': optimizer.state_dict(),
                    'epoch': epoch,
                    'val_acc': val_acc,
                    'val_profit_mae': val_profit_mae
                }, model_path, _use_new_zipfile_serialization=False)
                print(f"  ✅ 保存最佳模型: Val Acc={val_acc:.4f}, Val Profit MAE={val_profit_mae:.6f}")
            else:
                patience_counter += 1
                if patience_counter >= patience:
                    print(f"  早停触发（patience={patience}）")
                    break
        
        self.results['transformer'] = {
            'best_val_acc': best_val_acc,
            'best_val_profit_mae': best_val_profit_mae,
            'model_path': os.path.join(self.data_dir, 'best_transformer_with_profit.pth')
        }
        
        return model
    
    def train_gru_model(self, train_data, val_data, seq_length=50):
        """训练GRU模型（支持收益率预测）"""
        print("\n" + "="*70)
        print("训练GRU模型（支持收益率预测）")
        print("="*70)
        
        X_train, y_train, y_profit_train = train_data
        X_val, y_val, y_profit_val = val_data
        
        # 创建支持收益率预测的GRU模型
        input_size = X_train.shape[2]  # 46维
        model = TradingGRUWithProfit(
            input_size=input_size,
            hidden_size=128,
            num_layers=3,
            output_size=3,
            predict_profit=True
        ).to(self.device)
        
        # 优化器和损失函数
        optimizer = torch.optim.AdamW(model.parameters(), lr=0.001, weight_decay=1e-4)
        action_criterion = nn.CrossEntropyLoss()
        profit_criterion = nn.MSELoss()
        
        # 准备数据
        train_dataset = TensorDataset(
            torch.tensor(X_train, dtype=torch.float32),
            torch.tensor(y_train, dtype=torch.long),
            torch.tensor(y_profit_train, dtype=torch.float32)
        )
        val_dataset = TensorDataset(
            torch.tensor(X_val, dtype=torch.float32),
            torch.tensor(y_val, dtype=torch.long),
            torch.tensor(y_profit_val, dtype=torch.float32)
        )
        
        # 根据序列长度动态调整批次大小（长序列需要更小的批次）
        if seq_length >= 500:
            batch_size = 8  # 长序列使用小批次
        elif seq_length >= 300:
            batch_size = 16
        else:
            batch_size = 32
        
        train_loader = DataLoader(train_dataset, batch_size=batch_size, shuffle=True)
        val_loader = DataLoader(val_dataset, batch_size=batch_size, shuffle=False)
        
        # 训练模型
        best_val_acc = 0
        best_val_profit_mae = float('inf')
        patience = 10
        patience_counter = 0
        
        for epoch in range(self.epochs):
            # 训练阶段
            model.train()
            train_loss = 0
            train_correct = 0
            train_total = 0
            train_profit_errors = []
            
            for batch_x, batch_y, batch_y_profit in train_loader:
                batch_x = batch_x.to(self.device)
                batch_y = batch_y.to(self.device)
                batch_y_profit = batch_y_profit.to(self.device)
                
                optimizer.zero_grad()
                model_output = model(batch_x)
                
                if isinstance(model_output, tuple) and len(model_output) >= 2:
                    action_logits = model_output[0]
                    profit = model_output[1]
                    
                    # 动作分类损失
                    action_loss = action_criterion(action_logits, batch_y)
                    
                    # 收益率损失
                    profit_loss = profit_criterion(profit.squeeze(), batch_y_profit)
                    
                    # 组合损失
                    loss = action_loss + 1.0 * profit_loss
                    
                    loss.backward()
                    torch.nn.utils.clip_grad_norm_(model.parameters(), max_norm=1.0)
                    optimizer.step()
                    
                    train_loss += loss.item()
                    predictions = torch.argmax(action_logits, dim=1)
                    train_correct += (predictions == batch_y).sum().item()
                    train_total += batch_y.size(0)
                    
                    # 计算收益率误差
                    profit_errors = torch.abs(profit.squeeze() - batch_y_profit)
                    train_profit_errors.extend(profit_errors.detach().cpu().numpy().tolist())
            
            train_acc = train_correct / train_total if train_total > 0 else 0
            train_profit_mae = np.mean(train_profit_errors) if train_profit_errors else None
            
            # 验证阶段
            model.eval()
            val_loss = 0
            val_correct = 0
            val_total = 0
            val_profit_errors = []
            
            with torch.no_grad():
                for batch_x, batch_y, batch_y_profit in val_loader:
                    batch_x = batch_x.to(self.device)
                    batch_y = batch_y.to(self.device)
                    batch_y_profit = batch_y_profit.to(self.device)
                    
                    model_output = model(batch_x)
                    
                    if isinstance(model_output, tuple) and len(model_output) >= 2:
                        action_logits = model_output[0]
                        profit = model_output[1]
                        
                        action_loss = action_criterion(action_logits, batch_y)
                        profit_loss = profit_criterion(profit.squeeze(), batch_y_profit)
                        loss = action_loss + 1.0 * profit_loss
                        
                        val_loss += loss.item()
                        predictions = torch.argmax(action_logits, dim=1)
                        val_correct += (predictions == batch_y).sum().item()
                        val_total += batch_y.size(0)
                        
                        profit_errors = torch.abs(profit.squeeze() - batch_y_profit)
                        val_profit_errors.extend(profit_errors.detach().cpu().numpy().tolist())
            
            val_acc = val_correct / val_total if val_total > 0 else 0
            val_profit_mae = np.mean(val_profit_errors) if val_profit_errors else None
            
            train_profit_str = f"{train_profit_mae:.6f}" if train_profit_mae is not None else "N/A"
            val_profit_str = f"{val_profit_mae:.6f}" if val_profit_mae is not None else "N/A"
            print(f"Epoch {epoch+1}/{self.epochs}: Train Acc={train_acc:.4f}, Train Profit MAE={train_profit_str}, "
                  f"Val Acc={val_acc:.4f}, Val Profit MAE={val_profit_str}")
            
            # 保存最佳模型
            if val_acc > best_val_acc or (val_acc == best_val_acc and val_profit_mae < best_val_profit_mae):
                best_val_acc = val_acc
                best_val_profit_mae = val_profit_mae if val_profit_mae else float('inf')
                patience_counter = 0
                
                model_path = os.path.join(self.data_dir, 'best_gru_with_profit.pth')
                torch.save({
                    'seq_length': seq_length,
                    'model_state_dict': model.state_dict(),
                    'optimizer_state_dict': optimizer.state_dict(),
                    'epoch': epoch,
                    'val_acc': val_acc,
                    'val_profit_mae': val_profit_mae
                }, model_path, _use_new_zipfile_serialization=False)
                print(f"  ✅ 保存最佳模型: Val Acc={val_acc:.4f}, Val Profit MAE={val_profit_mae:.6f}")
            else:
                patience_counter += 1
                if patience_counter >= patience:
                    print(f"  早停触发（patience={patience}）")
                    break
        
        self.results['gru'] = {
            'best_val_acc': best_val_acc,
            'best_val_profit_mae': best_val_profit_mae,
            'model_path': os.path.join(self.data_dir, 'best_gru_with_profit.pth')
        }
        
        return model
    
    def calculate_class_weights(self, y):
        """计算类别权重以处理不平衡数据"""
        import numpy as np
        classes, counts = np.unique(y, return_counts=True)
        total_samples = len(y)
        weights = []
        for count in counts:
            weight = total_samples / (len(classes) * count)
            weights.append(weight)
        class_weights = torch.FloatTensor(weights).to(self.device)
        return class_weights
    
    def train_enhanced_transformer_model(self, train_data, val_data, seq_length=50):
        """训练Enhanced Transformer模型（保持大容量，使用大模型防过拟合方案）"""
        print("\n" + "="*70)
        print("训练Enhanced Transformer模型（保持大容量，使用大模型防过拟合方案）")
        print("="*70)
        
        X_train, y_train, y_profit_train = train_data
        X_val, y_val, y_profit_val = val_data
        
        # 计算类别权重（处理类别不平衡）
        class_weights = self.calculate_class_weights(y_train)
        print(f"\n类别权重: {class_weights.cpu().numpy()}")
        
        # 1. 使用保持大容量的Enhanced Transformer（d_model=512, num_layers=8）
        input_size = X_train.shape[2]  # 46维
        base_model = EnhancedTradingTransformerWithProfit(
            input_size=input_size,
            nhead=8,
            num_layers=8,  # 保持8层
            output_size=3,
            d_model=512,  # 保持512
            predict_profit=True
        ).to(self.device)
        
        # 打印基础模型参数量
        total_params = sum(p.numel() for p in base_model.parameters())
        print(f"\n基础模型参数量: {total_params:,} ({total_params * 4 / (1024*1024):.2f} MB)")
        
        # 2. 尝试加载预训练模型（如果有）
        pretrained_path = os.path.join(self.data_dir, 'pretrained_return_model.pth')
        if os.path.exists(pretrained_path):
            try:
                print(f"\n尝试加载预训练模型: {pretrained_path}")
                pretrained = torch.load(pretrained_path, map_location=self.device, weights_only=False)
                model_dict = base_model.state_dict()
                pretrained_dict = {k: v for k, v in pretrained.get('model_state_dict', pretrained).items() 
                                 if k in model_dict and model_dict[k].shape == v.shape}
                model_dict.update(pretrained_dict)
                base_model.load_state_dict(model_dict, strict=False)
                print(f"✅ 加载了 {len(pretrained_dict)} 个预训练层")
            except Exception as e:
                print(f"⚠️ 预训练模型加载失败: {e}，使用随机初始化")
        
        # 3. 参数高效微调（PEFT）- 冻结Transformer层，只训练分类头和收益率头
        print(f"\n应用参数高效微调（PEFT）")
        print(f"策略: 冻结Transformer所有层，只训练分类头和收益率头")
        
        # 冻结Transformer的所有层（input_projection, transformer, attention_pool）
        for name, param in base_model.named_parameters():
            if 'input_projection' in name or 'transformer' in name or 'attention_pool' in name:
                param.requires_grad = False
        
        # 保持分类头和收益率头可训练
        for name, param in base_model.named_parameters():
            if 'action_head' in name or 'profit_head' in name:
                param.requires_grad = True
        
        model = base_model
        
        # 打印PEFT参数统计
        trainable_params = sum(p.numel() for p in model.parameters() if p.requires_grad)
        frozen_params = sum(p.numel() for p in model.parameters() if not p.requires_grad)
        print(f"\nPEFT参数统计:")
        print(f"  总参数量: {total_params:,}")
        print(f"  冻结参数: {frozen_params:,} ({frozen_params/total_params*100:.2f}%)")
        print(f"  可训练参数: {trainable_params:,} ({trainable_params/total_params*100:.2f}%)")
        print(f"  数据/可训练参数比例: {len(X_train)}/{trainable_params} = {len(X_train)/trainable_params:.2f}:1")
        
        # 4. 优化器和损失函数（增强正则化）
        optimizer = torch.optim.AdamW(
            [p for p in model.parameters() if p.requires_grad], 
            lr=2e-4,
            weight_decay=5e-3  # 增加权重衰减（从1e-3增加到5e-3）
        )
        # 使用Warmup + CosineAnnealingLR
        from torch.optim.lr_scheduler import LambdaLR
        def lr_lambda(epoch):
            warmup_epochs = 5
            if epoch < warmup_epochs:
                return epoch / warmup_epochs
            else:
                return 0.5 * (1 + np.cos(np.pi * (epoch - warmup_epochs) / (50 - warmup_epochs)))
        scheduler = LambdaLR(optimizer, lr_lambda)
        
        # 5. 使用标签平滑 + 类别权重 + Focal Loss
        print(f"\n使用标签平滑 (smoothing=0.2) + 类别权重 + Focal Loss")
        action_criterion_smooth = LabelSmoothingCrossEntropy(smoothing=0.2, weight=class_weights)
        action_criterion_focal = FocalLoss(alpha=class_weights, gamma=2.0).to(self.device)
        # 组合使用：70% Label Smoothing + 30% Focal Loss
        action_criterion = lambda pred, target: 0.7 * action_criterion_smooth(pred, target) + 0.3 * action_criterion_focal(pred, target)
        profit_criterion = nn.MSELoss()
        
        # 准备数据
        train_dataset = TensorDataset(
            torch.tensor(X_train, dtype=torch.float32),
            torch.tensor(y_train, dtype=torch.long),
            torch.tensor(y_profit_train, dtype=torch.float32)
        )
        val_dataset = TensorDataset(
            torch.tensor(X_val, dtype=torch.float32),
            torch.tensor(y_val, dtype=torch.long),
            torch.tensor(y_profit_val, dtype=torch.float32)
        )
        
        # 6. 数据增强（Mixup）
        use_mixup = True
        mixup_alpha = 0.2
        
        # 根据序列长度动态调整批次大小（长序列需要更小的批次）
        if seq_length >= 500:
            batch_size = 8  # 长序列使用小批次
        elif seq_length >= 300:
            batch_size = 16
        else:
            batch_size = 32
        
        train_loader = DataLoader(train_dataset, batch_size=batch_size, shuffle=True)
        val_loader = DataLoader(val_dataset, batch_size=batch_size, shuffle=False)
        
        # 训练模型
        best_val_acc = 0
        best_val_profit_mae = float('inf')
        patience = 10
        patience_counter = 0
        
        for epoch in range(self.epochs):
            # 训练阶段
            model.train()
            train_loss = 0
            train_correct = 0
            train_total = 0
            train_profit_errors = []
            
            for batch_x, batch_y, batch_y_profit in train_loader:
                batch_x = batch_x.to(self.device)
                batch_y = batch_y.to(self.device)
                batch_y_profit = batch_y_profit.to(self.device)
                
                optimizer.zero_grad()
                model_output = model(batch_x)
                
                if isinstance(model_output, tuple) and len(model_output) >= 2:
                    action_logits = model_output[0]
                    profit = model_output[1]
                    
                    # 动作分类损失
                    action_loss = action_criterion(action_logits, batch_y)
                    
                    # 收益率损失
                    profit_loss = profit_criterion(profit.squeeze(), batch_y_profit)
                    
                    # 组合损失
                    loss = action_loss + 1.0 * profit_loss
                    
                    loss.backward()
                    torch.nn.utils.clip_grad_norm_(model.parameters(), max_norm=1.0)
                    optimizer.step()
                    
                    train_loss += loss.item()
                    predictions = torch.argmax(action_logits, dim=1)
                    train_correct += (predictions == batch_y).sum().item()
                    train_total += batch_y.size(0)
                    
                    # 计算收益率误差
                    profit_errors = torch.abs(profit.squeeze() - batch_y_profit)
                    train_profit_errors.extend(profit_errors.detach().cpu().numpy().tolist())
            
            train_acc = train_correct / train_total if train_total > 0 else 0
            train_profit_mae = np.mean(train_profit_errors) if train_profit_errors else None
            
            # 验证阶段
            model.eval()
            val_loss = 0
            val_correct = 0
            val_total = 0
            val_profit_errors = []
            
            with torch.no_grad():
                for batch_x, batch_y, batch_y_profit in val_loader:
                    batch_x = batch_x.to(self.device)
                    batch_y = batch_y.to(self.device)
                    batch_y_profit = batch_y_profit.to(self.device)
                    
                    model_output = model(batch_x)
                    
                    if isinstance(model_output, tuple) and len(model_output) >= 2:
                        action_logits = model_output[0]
                        profit = model_output[1]
                        
                        action_loss = action_criterion(action_logits, batch_y)
                        profit_loss = profit_criterion(profit.squeeze(), batch_y_profit)
                        loss = action_loss + 1.0 * profit_loss
                        
                        val_loss += loss.item()
                        predictions = torch.argmax(action_logits, dim=1)
                        val_correct += (predictions == batch_y).sum().item()
                        val_total += batch_y.size(0)
                        
                        profit_errors = torch.abs(profit.squeeze() - batch_y_profit)
                        val_profit_errors.extend(profit_errors.detach().cpu().numpy().tolist())
            
            val_acc = val_correct / val_total if val_total > 0 else 0
            val_profit_mae = np.mean(val_profit_errors) if val_profit_errors else None
            
            # 更新学习率
            scheduler.step()
            current_lr = optimizer.param_groups[0]['lr']
            
            train_profit_str = f"{train_profit_mae:.6f}" if train_profit_mae is not None else "N/A"
            val_profit_str = f"{val_profit_mae:.6f}" if val_profit_mae is not None else "N/A"
            print(f"Epoch {epoch+1}/{self.epochs}: Train Acc={train_acc:.4f}, Train Profit MAE={train_profit_str}, "
                  f"Val Acc={val_acc:.4f}, Val Profit MAE={val_profit_str}, LR={current_lr:.6f}")
            
            # 保存最佳模型
            if val_acc > best_val_acc or (val_acc == best_val_acc and val_profit_mae < best_val_profit_mae):
                best_val_acc = val_acc
                best_val_profit_mae = val_profit_mae if val_profit_mae else float('inf')
                patience_counter = 0
                
                model_path = os.path.join(self.data_dir, 'best_enhanced_transformer_peft.pth')
                torch.save({
                    'seq_length': seq_length,
                    'model_state_dict': model.state_dict(),
                    'optimizer_state_dict': optimizer.state_dict(),
                    'scheduler_state_dict': scheduler.state_dict(),
                    'epoch': epoch,
                    'val_acc': val_acc,
                    'val_profit_mae': val_profit_mae
                }, model_path, _use_new_zipfile_serialization=False)
                print(f"  ✅ 保存最佳模型: Val Acc={val_acc:.4f}, Val Profit MAE={val_profit_mae:.6f}")
            else:
                patience_counter += 1
                if patience_counter >= patience:
                    print(f"  早停触发（patience={patience}）")
                    break
        
        self.results['enhanced_transformer_peft'] = {
            'best_val_acc': best_val_acc,
            'best_val_profit_mae': best_val_profit_mae,
            'model_path': os.path.join(self.data_dir, 'best_enhanced_transformer_peft.pth')
        }
    
    def train_moe_transformer_model(self, train_data, val_data, seq_length=50):
        """训练MoE Transformer模型（使用MoE和稀疏注意力）"""
        print("\n" + "="*70)
        print("训练MoE Transformer模型（使用MoE和稀疏注意力）")
        print("="*70)
        
        X_train, y_train, y_profit_train = train_data
        X_val, y_val, y_profit_val = val_data
        
        # 计算类别权重
        class_weights = self.calculate_class_weights(y_train)
        print(f"\n类别权重: {class_weights.cpu().numpy()}")
        
        # 创建MoE Transformer模型（减少参数量以节省内存）
        input_size = X_train.shape[2]
        model = MoETradingTransformerWithProfit(
            input_size=input_size,
            nhead=8,
            num_layers=6,  # 从8层减少到6层（减少内存）
            output_size=3,
            d_model=256,  # 从512减少到256（减少内存）
            predict_profit=True,
            num_experts=4,  # 从8个专家减少到4个（减少内存）
            top_k=2,  # 每次激活2个专家（稀疏激活率50%）
            window_size=20,  # 局部窗口注意力（每个位置只关注前后20个位置）
            attention_dropout_rate=0.1  # 10%的注意力头dropout
        ).to(self.device)
        
        # 打印模型参数量
        total_params = sum(p.numel() for p in model.parameters())
        trainable_params = sum(p.numel() for p in model.parameters() if p.requires_grad)
        print(f"\n模型参数量:")
        print(f"  总参数量: {total_params:,} ({total_params * 4 / (1024*1024):.2f} MB)")
        print(f"  可训练参数: {trainable_params:,} ({trainable_params/total_params*100:.2f}%)")
        print(f"  数据/可训练参数比例: {len(X_train)}/{trainable_params} = {len(X_train)/trainable_params:.2f}:1")
        print(f"\nMoE配置:")
        print(f"  专家数量: 4")
        print(f"  每次激活专家数: 2 (稀疏激活率: 50%)")
        print(f"  稀疏注意力窗口: 20 (局部窗口)")
        print(f"  因果掩码: 开启 (防未来信息泄露)")
        print(f"  注意力头dropout: 10%")
        print(f"  层数: 6 (从8减少)")
        print(f"  d_model: 256 (从512减少)")
        
        # 优化器和损失函数（金融类别不平衡时可用 Focal Loss）
        optimizer = torch.optim.AdamW(model.parameters(), lr=2e-4, weight_decay=1e-3)
        scheduler = torch.optim.lr_scheduler.CosineAnnealingLR(optimizer, T_max=50, eta_min=1e-6)
        use_focal_loss = True  # 设计文档建议：类别不平衡时用 Focal Loss
        if use_focal_loss:
            action_criterion = FocalLoss(alpha=class_weights, gamma=2.0).to(self.device)
        else:
            action_criterion = LabelSmoothingCrossEntropy(smoothing=0.2, weight=class_weights)
        profit_criterion = nn.MSELoss()
        
        # MoE负载均衡损失的权重
        moe_aux_loss_weight = 0.01
        
        # 准备数据
        train_dataset = TensorDataset(
            torch.tensor(X_train, dtype=torch.float32),
            torch.tensor(y_train, dtype=torch.long),
            torch.tensor(y_profit_train, dtype=torch.float32)
        )
        val_dataset = TensorDataset(
            torch.tensor(X_val, dtype=torch.float32),
            torch.tensor(y_val, dtype=torch.long),
            torch.tensor(y_profit_val, dtype=torch.float32)
        )
        
        # 根据序列长度动态调整批次大小（长序列需要更小的批次）
        if seq_length >= 500:
            batch_size = 8  # 长序列使用小批次
        elif seq_length >= 300:
            batch_size = 16
        else:
            batch_size = 32
        
        train_loader = DataLoader(train_dataset, batch_size=batch_size, shuffle=True)
        val_loader = DataLoader(val_dataset, batch_size=batch_size, shuffle=False)
        
        # 训练模型
        best_val_acc = 0
        best_val_profit_mae = float('inf')
        patience = 10
        patience_counter = 0
        
        for epoch in range(self.epochs):
            # 训练阶段
            model.train()
            train_loss = 0
            train_correct = 0
            train_total = 0
            train_profit_errors = []
            total_moe_aux_loss = 0
            
            for batch_x, batch_y, batch_y_profit in train_loader:
                batch_x = batch_x.to(self.device)
                batch_y = batch_y.to(self.device)
                batch_y_profit = batch_y_profit.to(self.device)
                
                # 数据增强（Mixup + 高级增强）
                apply_aug = np.random.random()
                if apply_aug < 0.3:
                    # Mixup
                    indices = torch.randperm(batch_x.size(0))
                    batch_x2 = batch_x[indices]
                    batch_y2 = batch_y[indices]
                    batch_y_profit2 = batch_y_profit[indices]
                    
                    lam = np.random.beta(0.2, 0.2)
                    batch_x = lam * batch_x + (1 - lam) * batch_x2
                    batch_y_profit = lam * batch_y_profit + (1 - lam) * batch_y_profit2
                elif apply_aug < 0.6:
                    # 高级增强（时间序列特定的增强）
                    batch_x_np = batch_x.cpu().numpy()
                    augmented_batch = []
                    for i in range(batch_x_np.shape[0]):
                        aug_x = AdvancedDataAugmentation.apply_augmentation(batch_x_np[i], 'random')
                        augmented_batch.append(aug_x)
                    batch_x = torch.tensor(np.array(augmented_batch), dtype=torch.float32).to(self.device)
                
                optimizer.zero_grad()
                model_output = model(batch_x)
                
                # MoE模型返回((outputs), aux_loss)
                moe_aux_loss = 0
                if isinstance(model_output, tuple) and len(model_output) == 2:
                    outputs, moe_aux_loss = model_output
                    if isinstance(outputs, tuple) and len(outputs) >= 2:
                        action_logits = outputs[0]
                        profit = outputs[1]
                    else:
                        action_logits = outputs
                        profit = None
                elif isinstance(model_output, tuple) and len(model_output) >= 2:
                    # 标准模型返回(action_logits, profit)
                    action_logits = model_output[0]
                    profit = model_output[1]
                else:
                    action_logits = model_output
                    profit = None
                
                # 动作分类损失
                action_loss = action_criterion(action_logits, batch_y)
                
                # 收益率损失
                if profit is not None:
                    profit_loss = profit_criterion(profit.squeeze(), batch_y_profit)
                    loss = action_loss + 1.0 * profit_loss + moe_aux_loss_weight * moe_aux_loss
                else:
                    loss = action_loss + moe_aux_loss_weight * moe_aux_loss
                
                loss.backward()
                torch.nn.utils.clip_grad_norm_(model.parameters(), max_norm=1.0)
                optimizer.step()
                
                train_loss += loss.item()
                total_moe_aux_loss += moe_aux_loss.item() if isinstance(moe_aux_loss, torch.Tensor) else moe_aux_loss
                
                _, predicted = torch.max(action_logits.data, 1)
                train_total += batch_y.size(0)
                train_correct += (predicted == batch_y).sum().item()
                
                if profit is not None:
                    train_profit_errors.append(torch.abs(profit.squeeze() - batch_y_profit).mean().item())
            
            # 验证阶段
            model.eval()
            val_loss = 0
            val_correct = 0
            val_total = 0
            val_profit_errors = []
            val_moe_aux_loss = 0
            
            with torch.no_grad():
                for batch_x, batch_y, batch_y_profit in val_loader:
                    batch_x = batch_x.to(self.device)
                    batch_y = batch_y.to(self.device)
                    batch_y_profit = batch_y_profit.to(self.device)
                    
                    model_output = model(batch_x)
                    
                    # MoE模型返回((outputs), aux_loss)
                    moe_aux_loss = 0
                    if isinstance(model_output, tuple) and len(model_output) == 2:
                        outputs, moe_aux_loss = model_output
                        if isinstance(outputs, tuple) and len(outputs) >= 2:
                            action_logits = outputs[0]
                            profit = outputs[1]
                        else:
                            action_logits = outputs
                            profit = None
                    elif isinstance(model_output, tuple) and len(model_output) >= 2:
                        # 标准模型返回(action_logits, profit)
                        action_logits = model_output[0]
                        profit = model_output[1]
                    else:
                        action_logits = model_output
                        profit = None
                    
                    action_loss = action_criterion(action_logits, batch_y)
                    
                    if profit is not None:
                        profit_loss = profit_criterion(profit.squeeze(), batch_y_profit)
                        loss = action_loss + 1.0 * profit_loss + moe_aux_loss_weight * moe_aux_loss
                    else:
                        loss = action_loss + moe_aux_loss_weight * moe_aux_loss
                    
                    val_loss += loss.item()
                    val_moe_aux_loss += moe_aux_loss.item() if isinstance(moe_aux_loss, torch.Tensor) else moe_aux_loss
                    
                    _, predicted = torch.max(action_logits.data, 1)
                    val_total += batch_y.size(0)
                    val_correct += (predicted == batch_y).sum().item()
                    
                    if profit is not None:
                        val_profit_errors.append(torch.abs(profit.squeeze() - batch_y_profit).mean().item())
            
            train_acc = train_correct / train_total if train_total > 0 else 0
            val_acc = val_correct / val_total if val_total > 0 else 0
            train_profit_mae = np.mean(train_profit_errors) if train_profit_errors else None
            val_profit_mae = np.mean(val_profit_errors) if val_profit_errors else None
            
            # 更新学习率
            scheduler.step()
            current_lr = optimizer.param_groups[0]['lr']
            
            train_profit_str = f"{train_profit_mae:.6f}" if train_profit_mae is not None else "N/A"
            val_profit_str = f"{val_profit_mae:.6f}" if val_profit_mae is not None else "N/A"
            print(f"Epoch {epoch+1}/{self.epochs}: Train Acc={train_acc:.4f}, Train Profit MAE={train_profit_str}, "
                  f"Val Acc={val_acc:.4f}, Val Profit MAE={val_profit_str}, "
                  f"MoE Aux Loss={total_moe_aux_loss/len(train_loader):.6f}, LR={current_lr:.6f}")
            
            # 保存最佳模型（带算法版本，便于对比）
            if val_acc > best_val_acc or (val_acc == best_val_acc and val_profit_mae is not None and val_profit_mae < best_val_profit_mae):
                best_val_acc = val_acc
                if val_profit_mae is not None:
                    best_val_profit_mae = val_profit_mae
                algo_version = get_current_version()
                checkpoint = {
                    'seq_length': seq_length,
                    'model_state_dict': model.state_dict(),
                    'val_acc': best_val_acc,
                    'val_profit_mae': best_val_profit_mae,
                    'epoch': epoch + 1,
                    'algorithm_version': algo_version,
                }
                # 版本化路径，便于多版本对比
                model_path_versioned = os.path.join(self.data_dir, f'best_moe_transformer_v{algo_version}.pth')
                torch.save(checkpoint, model_path_versioned, _use_new_zipfile_serialization=False)
                # 同时写当前默认路径，便于现有推理/DEMO 直接加载
                model_path_default = os.path.join(self.data_dir, 'best_moe_transformer.pth')
                torch.save(checkpoint, model_path_default, _use_new_zipfile_serialization=False)
                print(f"  ✅ 保存最佳模型 (v{algo_version}): Val Acc={best_val_acc:.4f}, Val Profit MAE={val_profit_str}")
                patience_counter = 0
            else:
                patience_counter += 1
                if patience_counter >= patience:
                    print(f"  早停触发（patience={patience}）")
                    break
        
        algo_version = get_current_version()
        self.results['moe_transformer'] = {
            'best_val_acc': best_val_acc,
            'best_val_profit_mae': best_val_profit_mae,
            'model_path': os.path.join(self.data_dir, 'best_moe_transformer.pth'),
            'model_path_versioned': os.path.join(self.data_dir, f'best_moe_transformer_v{algo_version}.pth'),
            'algorithm_version': algo_version,
        }
        
        return model
    
    def compare_models(self):
        """对比模型结果"""
        print("\n" + "="*70)
        print("模型对比结果")
        print("="*70)
        
        print("\n模型性能对比:")
        print("-" * 70)
        print(f"{'模型':<20} {'验证准确率':<15} {'收益率MAE':<15} {'备注':<20}")
        print("-" * 70)
        
        for model_name, result in self.results.items():
            val_acc = result.get('best_val_acc', 0.0)
            profit_mae = result.get('best_val_profit_mae', None)
            note = result.get('note', '')
            
            profit_str = f"{profit_mae:.6f}" if profit_mae else "N/A"
            print(f"{model_name:<20} {val_acc:<15.4f} {profit_str:<15} {note:<20}")
        
        # 保存对比结果
        comparison_path = os.path.join(self.data_dir, 'model_comparison_results.txt')
        with open(comparison_path, 'w', encoding='utf-8') as f:
            f.write("模型对比结果\n")
            f.write("="*70 + "\n")
            f.write(f"{'模型':<20} {'验证准确率':<15} {'收益率MAE':<15} {'备注':<20}\n")
            f.write("-" * 70 + "\n")
            for model_name, result in self.results.items():
                val_acc = result.get('best_val_acc', 0.0)
                profit_mae = result.get('best_val_profit_mae', None)
                note = result.get('note', '')
                profit_str = f"{profit_mae:.6f}" if profit_mae else "N/A"
                f.write(f"{model_name:<20} {val_acc:<15.4f} {profit_str:<15} {note:<20}\n")
        
        print(f"\n对比结果已保存到: {comparison_path}")
    
    def run(self):
        """运行完整的训练和对比流程"""
        print("="*70)
        print("多模型对比训练")
        print("="*70)
        
        # 1. 加载数据
        df = self.load_training_data()
        
        # 2. 分析数据并确定最优序列长度
        total_samples = len(df)
        print(f"\n数据量: {total_samples:,} 个样本")
        
        if self.seq_length:
            seq_length = self.seq_length
        else:
            # 未指定时按数据量取，但不超过 128，避免显存和内存爆掉
            seq_length = max(50, min(128, int(total_samples * 0.1)))
        print(f"📊 序列长度: {seq_length} 步（≈ {seq_length/60:.1f} 小时，1 分钟线）")

        train_data, val_data = self.prepare_data_for_model(df, model_type='lstm', seq_length=seq_length)

        for name in self.models:
            self._refresh_device()
            getattr(self, MODEL_TRAINERS[name])(train_data, val_data, seq_length)

        # 6. 对比模型
        self.compare_models()
        
        print("\n✅ 训练和对比完成！")

def main():
    import argparse
    ap = argparse.ArgumentParser(description="训练 strategy_config.json 里的模型（LSTM/Transformer/GRU/Enhanced/MoE），权重写到数据目录")
    ap.add_argument("--data", help="训练数据：多周期特征表，或 1 分钟 OHLCV（time,open,high,low,close,volume，自动转换）。"
                                   "不填则用数据目录里最新的 training_data_multitimeframe_*.csv")
    ap.add_argument("--seq-length", type=int, default=None, help="序列长度，默认按数据量取 50~128")
    ap.add_argument("--max-samples", type=int, default=150000, help="样本上限（训练+验证），超过时均匀抽样；0 表示不限")
    ap.add_argument("--epochs", type=int, default=50)
    ap.add_argument("--models", default=",".join(MODEL_TRAINERS), help=f"逗号分隔，可选 {','.join(MODEL_TRAINERS)}")
    ap.add_argument("--device", choices=["cuda", "cpu"], help="强制设备；默认有 GPU 用 GPU")
    ap.add_argument("--gpu-until", help="HH:MM，此时刻之后开训的模型改用 CPU（如 03:00）")
    args = ap.parse_args()
    models = [m.strip() for m in args.models.split(",") if m.strip()]
    unknown = [m for m in models if m not in MODEL_TRAINERS]
    if unknown:
        ap.error(f"未知模型 {unknown}")
    ModelComparisonTrainer(
        data_file=args.data, seq_length=args.seq_length, max_samples=args.max_samples or None,
        epochs=args.epochs, models=models, device=args.device, gpu_until=args.gpu_until,
    ).run()


if __name__ == "__main__":
    main()
