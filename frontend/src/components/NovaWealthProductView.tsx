import ProductDetail from './Wealth/ProductDetail';
import type {NovaWealthProductView as View} from '../services/nova';
import './Wealth/novaWealth.css';

/** 模型查看某只理财产品后在该条回复下自动展示的产品详情卡：只读展示，不是任务卡。 */
export default function NovaWealthProductView({view}:{view:View}){
  return <section className="nova-wealth-card wealth-page nova-wealth-product-view" aria-label={`产品详情：${view.name||view.product_id}`}>
    <div className="nova-wealth-task-head"><div><h3>产品详情</h3><small>查询结果 · 历史净值不代表未来收益</small></div></div>
    <ProductDetail inline productId={view.product_id} productVersion={view.product_version??undefined} productName={view.name}
      chartPeriod={view.period} onClose={()=>{}}/>
  </section>;
}
