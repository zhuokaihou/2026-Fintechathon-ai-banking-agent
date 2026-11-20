import {createContext,useContext} from 'react';
import defaults from './formOptions.json';

/** 理财卡上下拉框、切换按钮与候选池分组的可选项。
 * 唯一定义在后端 domain/wealth_card_form.py：聊天卡从卡片数据的 form_options 读取（与模型读卡时的 options 相同），
 * formOptions.json 是聊天卡以外页面使用的同内容副本，由后端单元测试核对。 */
export type WealthControl='search_mode'|'category'|'budget_field'|'pool'|'input_mode'|'redemption_mode'|'period'|'chart_period';
export interface WealthChoice {value:string;label:string}
export type WealthFormOptions=Partial<Record<WealthControl,{label:string;choices:WealthChoice[]}>>;

const fallback=defaults as Record<WealthControl,{label:string;choices:WealthChoice[]}>;
export const WealthFormOptionsContext=createContext<WealthFormOptions|undefined>(undefined);

/** 某个控件的全部可选项：优先取当前卡片的 form_options。 */
export function useWealthChoices(control:WealthControl):WealthChoice[]{
  const card=useContext(WealthFormOptionsContext);
  return card?.[control]?.choices??fallback[control].choices;
}

/** 值 → 卡上显示的文字。 */
export function useWealthLabels(control:WealthControl):Record<string,string>{
  return Object.fromEntries(useWealthChoices(control).map(choice=>[choice.value,choice.label]));
}
